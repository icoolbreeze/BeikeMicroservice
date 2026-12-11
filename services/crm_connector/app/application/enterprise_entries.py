"""Allowlisted enterprise entries for local workbench direct launch.

Mirrors the direct-launchable entries in ``scripts/architecture_dashboard_data.py``
(CAS SSO entries plus Wandou PC via CRM puzu_lease_token localStorage injection).
The HTTP API only accepts a static ``entry_id`` from this allowlist and never
navigates to caller-supplied URLs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlparse

from app.domain.errors import UpstreamInvalidInputError

# Moma 文案 App：无会话网页落 #/login，需经页内「贝壳 SSO 登录」用 TGC 走官方
# CAS 换取该 App 自己的 Supabase 会话（见 docs/ke-app-credential-reuse.md 与
# services/crm_connector/docs/moma-app-access-probe-2026-11-20.md）。
MOMA_APP_AUTH_MODE = "moma_app_cas"
MOMA_COPY_APP_ID = "60758c5d-5f65-47aa-8238-645d8caaffb1"
MOMA_SSO_BUTTON_TEXT = "贝壳 SSO 登录"
MOMA_USER_PATH_MARKER = "/auth/v1/user"
MOMA_EXCHANGE_TIMEOUT_SECONDS = 20.0
_MOMA_APP_ID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)


def moma_app_id_from_url(url: str) -> str | None:
    """Extract the falcon App ID UUID segment from a Moma app URL."""
    try:
        path = urlparse(url).path
    except ValueError:
        return None
    for segment in path.split("/"):
        if _MOMA_APP_ID_RE.fullmatch(segment):
            return segment
    return None


def moma_session_storage_key(app_id: str) -> str:
    """Supabase session localStorage key used by the Moma app runtime."""
    return f"{app_id}.supabase.auth.token"


@dataclass(frozen=True)
class EnterpriseSsoEntry:
    entry_id: str
    name: str
    url: str
    group: str
    network: str
    auth_mode: str = "cas_sso"

    @property
    def moma_app_id(self) -> str | None:
        if self.auth_mode != MOMA_APP_AUTH_MODE:
            return None
        return moma_app_id_from_url(self.url)


ENTERPRISE_SSO_ENTRY_LIST: tuple[EnterpriseSsoEntry, ...] = (
    EnterpriseSsoEntry('sale_house', '买卖房源／合同下载／钥匙管理', 'https://house.link.lianjia.com/search/sale/default/gdiv_mt', '房产交易与 CRM', 'office_crm'),
    EnterpriseSsoEntry('rental_house', '普通租赁', 'https://lease-pz.link.lianjia.com/rent/house/list', '房产交易与 CRM', 'office_crm'),
    EnterpriseSsoEntry('trusteeship_home', '省心租托管', 'https://trusteeship.link.lianjia.com/', '房产交易与 CRM', 'office_crm'),
    EnterpriseSsoEntry('commercial_listing', '商铺写字楼（新版房源列表）', 'https://listing-de.ke.com/pc/de/list', '房产交易与 CRM', 'direct'),
    EnterpriseSsoEntry('new_house_map', '新房', 'https://link.fang.lianjia.com/map', '房产交易与 CRM', 'office'),
    EnterpriseSsoEntry('new_house_workbench', '新房工作台', 'https://xinfang.a.ke.com/', '房产交易与 CRM', 'office'),
    EnterpriseSsoEntry('new_house_deal', '新房成交管理', 'https://deal.fang.lianjia.com/', '房产交易与 CRM', 'office'),
    EnterpriseSsoEntry('newhouse_cps', '商圈房源聚焦', 'https://newhouse-cps.ke.com/grid/focus/admineActivity', '房产交易与 CRM', 'office'),
    EnterpriseSsoEntry('lead_ke', '口袋楼盘', 'https://lead.ke.com/', '房产交易与 CRM', 'office'),
    EnterpriseSsoEntry('hetong_link', '签约', 'https://hetong.link.lianjia.com//index', '房产交易与 CRM', 'office'),
    EnterpriseSsoEntry('customer_all', '客源', 'https://ke.deyoulife.com/customer-infrastructure/customer/page/allCustomer', '房产交易与 CRM', 'office'),
    EnterpriseSsoEntry('customer_share_pool', '共享池（旧客源入口）', 'https://ke.link.lianjia.com/customer/sharePool/page/list', '房产交易与 CRM', 'office'),
    EnterpriseSsoEntry('clue_potential', '我的潜在客户／客户公海', 'https://clue.a.ke.com/page/potential/customer/list', '房产交易与 CRM', 'office'),
    EnterpriseSsoEntry('contract_ke', '合同管理', 'https://contract.ke.com/', '房产交易与 CRM', 'office'),
    EnterpriseSsoEntry('link_home', 'Link 工作台首页', 'https://shouye.link.lianjia.com/shou/index', '办公协同', 'office'),
    EnterpriseSsoEntry('family_profile', '员工门户／个人档案', 'https://family.ke.com/myInfo/profile', '办公协同', 'office'),
    EnterpriseSsoEntry('notice_center', '客户端通知中心／IM', 'https://kemcc.ke.com/noticeCenter', '办公协同', 'office'),
    EnterpriseSsoEntry('xiaoxi_trend', '动态／系统消息', 'https://xiaoxi.link.lianjia.com//trend/index', '办公协同', 'office'),
    EnterpriseSsoEntry('helper_ke', '客服中心／业绩争议', 'https://helper.ke.com/', '办公协同', 'direct'),
    EnterpriseSsoEntry('m_jury', 'B 端纠纷调解', 'https://m-jury.ke.com/new/mediation/agentList', '办公协同', 'direct'),
    EnterpriseSsoEntry('xiaobei_ke', '小贝知道／财务指引', 'https://xiaobei.ke.com/', '办公协同', 'direct'),
    EnterpriseSsoEntry('study_ke', '培训', 'https://study.ke.com/', '办公协同', 'office'),
    EnterpriseSsoEntry('xinchou_ke', '薪酬', 'https://xinchou.ke.com/', '办公协同', 'office'),
    EnterpriseSsoEntry('nltx_ke', '职级平台', 'https://nltx.ke.com/pageo/integral-detail', '办公协同', 'office'),
    EnterpriseSsoEntry('wen_ke', '贝壳问卷', 'https://wen.ke.com/home/create', '办公协同', 'office'),
    EnterpriseSsoEntry('laozuo_library', '老左图书馆', 'https://m-intelligencecampus-hq.ke.com/LibraryBooking/bookingIndex', '办公协同', 'office'),
    EnterpriseSsoEntry('hr_ke', 'HR 门户', 'https://hr.ke.com/', '办公协同', 'office'),
    EnterpriseSsoEntry('jixiao_ke', '绩效与试用期', 'https://jixiao.ke.com/p/home', '办公协同', 'office_crm'),
    EnterpriseSsoEntry('moma_main', 'Moma 主站', 'https://moma.ke.com/nchat', '企业 AI', 'direct'),
    EnterpriseSsoEntry('wandou_pc', '豌豆', 'https://wandou.ke.com/chat', '企业 AI', 'direct', 'wandou_localstorage'),
    EnterpriseSsoEntry('letsai_ke', 'AI 门户', 'https://letsai.ke.com/', '企业 AI', 'direct'),
    EnterpriseSsoEntry('ai_ke', 'AI 平台（ai.ke.com）', 'https://ai.ke.com/', '企业 AI', 'office_crm'),
    EnterpriseSsoEntry('chatbi_ke', 'Chat BI 智能问数', 'https://chatbi.ke.com/', '企业 AI', 'direct'),
    EnterpriseSsoEntry('naohai_ke', '闹海／小伯乐', 'https://is-prod.ke.com/pages/chat', '企业 AI', 'direct'),
    EnterpriseSsoEntry(
        'moma_copy_app',
        'Moma 文案 App',
        'https://app-moma.ke.com/60758c5d-5f65-47aa-8238-645d8caaffb1/#/',
        '企业 AI',
        'direct',
        MOMA_APP_AUTH_MODE,
    ),
    EnterpriseSsoEntry('odin_portal', '管理驾驶舱', 'https://odin.ke.com/portal/1809', '经营与治理', 'office'),
    EnterpriseSsoEntry('codin_portal', 'CHO 驾驶舱', 'https://codin.ke.com/portal/3956/49460', '经营与治理', 'office'),
    EnterpriseSsoEntry('storm_yeji', '业绩排名', 'https://storm.link.lianjia.com/middle/yeji/index', '经营与治理', 'office'),
    EnterpriseSsoEntry('brand_ke', '金贝展位推广平台', 'https://brand.ke.com/', '经营与治理', 'office'),
    EnterpriseSsoEntry('convenience_print', '便民服务', 'https://content.lianjia.com/service/order/print', '经营与治理', 'office'),
    EnterpriseSsoEntry('limu_ke', '立木', 'https://limu.ke.com/recommend', '经营与治理', 'office'),
    EnterpriseSsoEntry('wrule_ke', '贝壳规则', 'https://wrule.ke.com/', '经营与治理', 'office'),
    EnterpriseSsoEntry('mknow_ke', '违纪通报', 'https://mknow.ke.com/', '经营与治理', 'office'),
    EnterpriseSsoEntry('cloud_intra', '贝壳云／产品树', 'https://cloud.intra.ke.com/home', '经营与治理', 'office'),
    EnterpriseSsoEntry('ishop_lianjia', '智慧门店', 'https://ishop.lianjia.com/admin/area', '经营与治理', 'office'),
)

ENTERPRISE_SSO_ENTRIES: dict[str, EnterpriseSsoEntry] = {
    entry.entry_id: entry for entry in ENTERPRISE_SSO_ENTRY_LIST
}


def resolve_enterprise_entry(entry_id: str) -> EnterpriseSsoEntry:
    """Resolve a strictly allowlisted enterprise entry id or raise invalid input."""
    key = (entry_id or "").strip()
    entry = ENTERPRISE_SSO_ENTRIES.get(key)
    if entry is None:
        raise UpstreamInvalidInputError(
            f"entry_id is not an allowlisted enterprise SSO entry: {key!r}"
        )
    return entry
