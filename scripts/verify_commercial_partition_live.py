"""Bounded live verification of commercial partitions. No production data or credential writes."""
from __future__ import annotations
import dataclasses,hashlib,json,logging,sqlite3,tempfile,time
from datetime import UTC,datetime
from pathlib import Path

def main():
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
    class Memory:
        def __init__(self,c):self.c=c
        def load_active(self):return self.c
        def save(self,c):self.c=c
        def invalidate(self,*a,**k):self.c=None
        def clear_expired(self,*a,**k):return 0
    cfg=load_settings();path=Path(cfg.credential_store_path)
    before=hashlib.sha256(path.read_bytes()).hexdigest()
    boot=KeComQrBootstrapProvider(cfg);session=KecomSessionProvider(cfg,Memory(_deserialize(path.read_bytes())),boot)
    class Paced:
        def __getattr__(self,name):return getattr(session,name)
        def authorized_fetch(self,request):
            response=session.authorized_fetch(request);time.sleep(.8);return response
    client=KecomCrmClient(Paced());client.get_commercial_user_context()
    cfg=dataclasses.replace(cfg,
        rental_archive_enabled=False,sale_archive_enabled=False,
        commercial_rental_archive_enabled=True,commercial_sale_archive_enabled=True,
        commercial_rental_archive_window_start="00:00",commercial_rental_archive_window_end="23:59",
        commercial_sale_archive_window_start="00:00",commercial_sale_archive_window_end="23:59")
    svc=ConnectorService(settings=cfg,session_provider=session,crm_client=client)
    report={"checks":[]}
    try:
        with tempfile.TemporaryDirectory(prefix="commercial-partition-live-") as td:
            for trade in ("rental","sale"):
                production=sqlite3.connect("file:/var/lib/crm-connector/commercial_"+trade+"_archive.sqlite3?mode=ro",uri=True)
                for kind in ("office","shop"):
                    store=CommercialArchiveStore(Path(td)/(trade+"-"+kind+".sqlite3"),trade_type=trade)
                    store.save_cursor(CommercialArchiveCursor(trade_type=trade,property_type=kind),datetime.now(UTC))
                    runner=CommercialArchiveRunner(cfg,svc,store,trade_type=trade,sleep=lambda _:None,uniform=lambda a,b:0)
                    for tick_count in range(32):
                        tick=runner.run_tick()
                        if store.counts()[0]>0:break
                    else:raise RuntimeError("NO_BOUNDED_LEAF")
                    assert tick.cursor.pending_detail_ids
                    detail=runner.run_tick();assert detail.detail_listing_id
                    with sqlite3.connect(store.db_path) as conn:
                        first=conn.execute("select coverage_status,abort_reason from crawl_runs where id=1").fetchone()
                        identities=[r[0] for r in conn.execute("select listing_id from listing_current")]
                        bands=[r[0] for r in conn.execute("select distinct price_band from listing_current")]
                    assert first==("partial","partitioned_result_window_no_deactivate")
                    new=sum(production.execute("select 1 from listing_current where listing_id=?",(identity,)).fetchone() is None for identity in identities)
                    report["checks"].append({"trade":trade,"property":kind,"partition_ticks":tick_count+1,
                        "leaf_rows":len(identities),"new_to_production":new,"leaf_price_bands":bands,
                        "details_complete":store.detail_counts()["complete"],"parent_partial":True})
                production.close()
        assert sum(x["new_to_production"] for x in report["checks"])>0
        assert before==hashlib.sha256(path.read_bytes()).hexdigest()
        report.update(result="passed",credentials_unchanged=True)
    finally:boot.close()
    print(json.dumps(report,ensure_ascii=False))
if __name__=="__main__":
    try:main()
    except Exception as e:
        print(json.dumps({"result":"failed","error_type":type(e).__name__,"code":getattr(e,"code",None)}));raise SystemExit(1)
