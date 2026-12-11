"""Bounded, real commercial archive/model deployment smoke; no credential writes."""
from __future__ import annotations
import argparse, dataclasses, hashlib, json, logging, os, sqlite3, time
from datetime import UTC, datetime
from pathlib import Path

class MemoryStore:
    def __init__(self, active): self.active=active
    def load_active(self): return self.active
    def save(self, credential): self.active=credential
    def invalidate(self,*a,**k): self.active=None
    def clear_expired(self,*a,**k): return 0

def run(mode, data_dir, vision_db):
    logging.disable(logging.CRITICAL)
    from app.infrastructure.settings import load_settings
    from app.infrastructure.windows_dpapi_credential_store import _deserialize
    from app.infrastructure.kecom_qr_bootstrap import KeComQrBootstrapProvider
    from app.infrastructure.kecom_session_provider import KecomSessionProvider
    from app.infrastructure.kecom_crm_client import KecomCrmClient
    from app.application.service import ConnectorService
    from app.application.commercial_archive import CommercialArchiveRunner
    from app.infrastructure.commercial_archive_plan import CommercialArchiveCursor
    from app.infrastructure.commercial_archive_store import CommercialArchiveStore
    from app.application.archive_vision import _batch,default_call_model,default_download_image
    from app.application.archive_photo_vision import _photo_batch,default_call_photo_model
    from app.application.archive_vision_backend import resolve_vision_provider
    cfg=load_settings()
    credential_path=Path(cfg.credential_store_path)
    credential_hash=hashlib.sha256(credential_path.read_bytes()).hexdigest()
    report={"mode":mode,"checks":{},"archives":{},"models":{}}
    def check(key,ok):
        report["checks"][key]=bool(ok)
        if not ok:
            error=RuntimeError("CHECK:"+key)
            error.verify_report=report
            raise error
    paths={t:data_dir/("commercial_"+t+"_archive.sqlite3") for t in ("rental","sale")}
    if mode=="stage":
        check("fresh_stage_archives",not any(p.exists() for p in paths.values()))
        data_dir.mkdir(parents=True,exist_ok=True)
        mem=MemoryStore(_deserialize(credential_path.read_bytes()))
        boot=KeComQrBootstrapProvider(cfg); session=KecomSessionProvider(cfg,mem,boot)
        class PacedSession:
            def __getattr__(self,n):return getattr(session,n)
            def authorized_fetch(self,request):
                response=session.authorized_fetch(request);time.sleep(.7);return response
        client=KecomCrmClient(PacedSession())
        test_cfg=dataclasses.replace(cfg,rental_archive_enabled=False,sale_archive_enabled=False,
            commercial_rental_archive_enabled=True,commercial_sale_archive_enabled=True,
            commercial_rental_archive_window_start="00:00",commercial_rental_archive_window_end="23:59",
            commercial_sale_archive_window_start="00:00",commercial_sale_archive_window_end="23:59",
            commercial_rental_archive_page_size=50,commercial_sale_archive_page_size=50)
        client.get_commercial_user_context()
        service=ConnectorService(settings=test_cfg,session_provider=session,crm_client=client)
        try:
            for trade in ("rental","sale"):
                store=CommercialArchiveStore(str(paths[trade]),trade_type=trade)
                for kind in ("office","shop"):
                    moment=datetime.now(UTC)
                    store.save_cursor(CommercialArchiveCursor(trade_type=trade,property_type=kind),moment)
                    runner=CommercialArchiveRunner(test_cfg,service,store,trade_type=trade,
                        sleep=lambda _:None,uniform=lambda a,b:0)
                    tick=runner.run_tick();check(trade+"_"+kind+"_list",tick.did_work and tick.pages_done==1)
                    cursor=store.load_cursor()
                    ids=list(cursor.pending_detail_ids)
                    def priority(ident):
                        row=store.get_listing(ident);data=row.payload.get("list",{}) if row else {}
                        return bool(data.get("title_image_url") or data.get("photos"))
                    ids.sort(key=priority,reverse=True)
                    cursor=dataclasses.replace(cursor,pending_detail_ids=tuple(ids))
                    store.save_cursor(cursor,datetime.now(UTC));runner._cursor=None
                    for _ in range(min(2,len(ids))):
                        detail_tick=runner.run_tick();check(trade+"_"+kind+"_detail_"+str(_),bool(detail_tick.detail_listing_id))
                    cursor=store.load_cursor()
                    if cursor.run_id is not None:
                        store.finish_run(cursor.run_id,status="ABORTED",finished_at=datetime.now(UTC),
                            abort_reason="bounded_deployment_seed",coverage_status="partial")
                store.save_cursor(CommercialArchiveCursor(trade_type=trade),datetime.now(UTC))
                totals=store.counts();details=store.detail_counts()
                check(trade+"_seed_has_both_types",set(store.property_type_counts())=={"office","shop"})
                check(trade+"_seed_details",details.get("complete",0)>=4)
                report["archives"][trade]={"total":totals[0],"active":totals[1],"detail_statuses":details,
                    "property_types":store.property_type_counts(),"cursor_reset_for_full_sweep":True}
        finally: boot.close()
    else:
        for trade,p in paths.items():
            c=sqlite3.connect(p.resolve().as_uri()+"?mode=ro",uri=True)
            report["archives"][trade]={"total":c.execute("select count(*) from listing_current").fetchone()[0]}
            c.close()
    check("configured_real_moma_provider",resolve_vision_provider()=="moma")
    for trade in ("rental","sale"):
        kwargs={"commercial_"+trade+"_db":str(paths[trade])}
        calls={"floor":0,"photo":0,"floor_valid":0,"photo_valid":0}
        def floor(blob):
            calls["floor"]+=1
            result=default_call_model(blob,min_request_interval=3.5)
            calls["floor_valid"]+=int(result is not None)
            return result
        def photo(blob,room):
            calls["photo"]+=1
            result=default_call_photo_model(blob,room_hint=room,min_request_interval=3.5)
            calls["photo_valid"]+=int(result is not None)
            return result
        metrics=_batch(None,None,str(vision_db),1,200,default_download_image,floor,**kwargs)
        time.sleep(3.5)
        photos=_photo_batch(None,None,str(vision_db),1,200,1,default_download_image,photo,**kwargs)
        check(trade+"_floor_no_errors",metrics["error"]==0 and not metrics.get("has_failure"))
        check(trade+"_photo_no_errors",photos["error"]==0 and not photos.get("has_failure"))
        if mode=="stage":
            check(trade+"_real_floor_model",calls["floor_valid"]>0)
            check(trade+"_real_photo_model",calls["photo_valid"]>0)
        else:
            check(trade+"_floor_ready",calls["floor_valid"]>0 or metrics.get("cache_hit",0)>0 or metrics.get("success",0)>0)
            check(trade+"_photo_ready",calls["photo_valid"]>0 or photos.get("cache_hit",0)>0 or photos.get("success",0)>0)
        report["models"][trade]={"real_calls":calls,
            "floor_metrics":{k:v for k,v in metrics.items() if isinstance(v,(int,float,bool))},
            "photo_metrics":{k:v for k,v in photos.items() if isinstance(v,(int,float,bool))}}
        time.sleep(3.5)
    c=sqlite3.connect(str(vision_db))
    report["recorded_model_ids"]={table:[{"model":r[0],"status":r[1],"count":r[2]} for r in c.execute(
        "select model_id,status,count(*) from "+table+" group by model_id,status")] for table in ["image_observation","photo_observation"]}
    c.close()
    check("credentials_unchanged",hashlib.sha256(credential_path.read_bytes()).hexdigest()==credential_hash)
    report["result"]="passed"
    return report

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--mode",choices=["stage","models"],required=True)
    parser.add_argument("--data-dir",required=True,type=Path)
    parser.add_argument("--vision-db",required=True,type=Path)
    args=parser.parse_args()
    try: result=run(args.mode,args.data_dir,args.vision_db);code=0
    except Exception as exc:
        result=getattr(exc,"verify_report",{})
        result.update({"result":"failed","error_type":type(exc).__name__,"error_code":getattr(exc,"code",None)})
        if isinstance(exc,RuntimeError) and str(exc).startswith("CHECK:"):result["failed_check"]=str(exc)[6:]
        code=1
    print(json.dumps(result,ensure_ascii=False,default=str))
    return code
if __name__=="__main__":raise SystemExit(main())
