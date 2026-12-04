"""积分账本（单用户版，为用户体系预留插口；积分余额以 hc 为唯一真实来源）。

设计要点：
- 积分余额与扣减完全走 hc 接口（app.gateway.hc_agent_client），本地不再维护任何余额表。
- 本地保留以下辅助表：
  * fin_template_order —— 高级分享模板生成订单（防重放 / 状态机 pending→done/refunded）
  * fin_credit_record —— 扣减流水留痕（仅记录 hc 扣减事实，不维护余额）
  * fin_share_unlock —— 分享统计当日解锁权益（本条当日 / 当日全量，不维护余额）
- 操作前只校验（check_balance），操作成功后才扣减（deduct / complete_template）；
  hc 无退还接口，故"失败路径"天然不扣、也无需退还。
- 场景枚举 SCENE_COST 集中定义计费点：分享解锁（单篇/当日）、对话每轮、日报生成、高级模板。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import datetime
from typing import Any

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, select, update
from sqlalchemy.exc import IntegrityError

# hc-agent-manager 积分扣减（严格模式：接口异常 / 非 200 一律抛 HCAgentDeductError）。
from app.gateway.hc_agent_client import (
    HCAgentDeductError,
    deduct_via_hc,
    get_remaining_points,
)
from prism_ext.business_db import LONG_TEXT
from prism_ext.identity import FinUser  # noqa: F401 -- register account FK target before isolated create_all
from prism_ext.ingest import _Base, _get_session

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 计费场景（金额可通过环境变量覆盖，如 CREDITS_COST_CHAT_TURN=2）
# ---------------------------------------------------------------------------

SCENE_COST: dict[str, int] = {
    "share_single": 5,  # 分享解锁-单篇
    "share_day": 15,  # 分享解锁-当日畅看
    "chat_turn": 1,  # 对话每轮（一问一答）
    "report_generate": 2,  # 手动生成一期日报
    "share_template": 5,
}

SCENE_NAMES: dict[str, str] = {
    "share_single": "分享解锁·单篇",
    "share_day": "分享解锁·当日畅看",
    "chat_turn": "AI 对话",
    "report_generate": "生成日报",
    "grant": "充值/赠送",
    "share_template": "高级分享模板",
}



def scene_cost(scene: str) -> int:
    """场景单价，支持环境变量覆盖（CREDITS_COST_<SCENE大写>）。"""
    env_key = f"CREDITS_COST_{scene.upper()}"
    return int(os.getenv(env_key) or SCENE_COST.get(scene, 0))


def _hc_available(user: str | None = None) -> bool:
    """hc 积分服务是否可用。

    未配置 HC_AGENT_BASE_URL / HC_AGENT_ENABLED=false / 无 token / 接口异常时返回 False。
    此时积分功能整体降级为「免积分放行」：不校验、不扣费，业务功能照常可用，
    避免 hc 缺失导致全站积分相关功能受限。
    """
    try:
        return get_remaining_points(user or _current_user()) is not None
    except Exception:
        return False


# ---------------------------------------------------------------------------
# 存储
# ---------------------------------------------------------------------------


class CreditRecord(_Base):
    __tablename__ = "fin_credit_record"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(String(36), ForeignKey("fin_user.id"), nullable=True, index=True)
    scene = Column(String(32), nullable=False)  # share_single/share_day/chat_turn/report_generate/grant
    amount = Column(Integer, nullable=False)  # 扣减为负，赠送为正
    ref_id = Column(String(128), default="", nullable=False)  # 关联对象（分享id/线程id等）
    balance_after = Column(Integer, nullable=True)
    remark = Column(String(256), default="", nullable=False)
    created_at = Column(DateTime, default=datetime.now, nullable=False, index=True)


_migrate_marker = True  # 表随 _Base.metadata.create_all 在首次 _get_session() 时创建


class TemplateOrder(_Base):
    __tablename__ = 'fin_template_order'
    id = Column(String(64), primary_key=True)
    user_id = Column(String(36), ForeignKey("fin_user.id"), nullable=False)
    fingerprint = Column(String(64), nullable=False)
    status = Column(String(16), nullable=False, default='pending')
    cost = Column(Integer, nullable=False, default=5)
    result_json = Column(LONG_TEXT, nullable=True)


class TemplatePaymentError(ValueError):
    def __init__(self, message: str, status: int = 402, balance: int = 0):
        super().__init__(message)
        self.status = status
        self.balance = balance


def reserve_template(order_id: str, report: dict) -> dict | None:
    """Reserve a template generation (5 credits) with per-request replay protection.

    操作前仅校验余额（check_balance 走 hc），不预扣；生成成功后才在
    complete_template 中经 hc 扣减。本地仅写入 fin_template_order（防重放 / 状态机），
    不再维护任何本地余额表。hc 不可用 / 余额不足时抛 TemplatePaymentError 交由上层提示。
    """
    user = _current_user()
    fingerprint = hashlib.sha256(json.dumps(report, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    with _get_session() as db:
        previous = db.get(TemplateOrder, order_id)
        if previous:
            if previous.user_id != user or previous.fingerprint != fingerprint:
                raise TemplatePaymentError('生成请求已变更，请重新确认', 409)
            if previous.status == 'done':
                return json.loads(previous.result_json)
            raise TemplatePaymentError('该请求正在处理或已失败，请重新发起', 409)
        # ---- 改为「操作前仅校验、生成成功后才扣」 ----
        # 不再在 reserve 阶段调用 hc 扣减；此处只校验余额是否够扣。
        # 扣费推迟到 complete_template（生成成功）时执行。hc 无退还接口，
        # 故生成失败路径自然不扣、也无需退还，从根本上消除「白扣 5 积分」。
        cost = scene_cost('share_template')  # 高级分享模板积分（可经环境变量覆盖）
        balance_info = check_balance('share_template', user)
        if not balance_info.get("enough"):
            raise TemplatePaymentError(
                '积分不足，当前模板需要 5 积分', 402, balance_info.get("balance", 0)
            )

        db.add(TemplateOrder(id=order_id, user_id=user, fingerprint=fingerprint, cost=cost, status='pending'))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise TemplatePaymentError('生成请求已在处理，请稍后查看', 409) from None
    return None


def complete_template(order_id: str, result: dict | None, *, session_factory=None, user_id: str | None = None) -> None:
    with (session_factory or _get_session)() as db:
        order = db.get(TemplateOrder, order_id)
        if not order or order.user_id != (user_id or _current_user()) or order.status != 'pending':
            return
        # Compare-and-set prevents duplicate completion/refund requests.
        status = 'done' if result else 'refunded'
        changed = db.execute(update(TemplateOrder).where(TemplateOrder.id == order_id, TemplateOrder.status == 'pending').values(status=status, result_json=json.dumps(result) if result else None))
        if not changed.rowcount:
            return
        # 仅当生成成功（status='done'）才扣费，且保证只扣一次（由上面的 CAS 收口）。
        # 生成失败（status='refunded'）不扣、也无需退还 —— hc 无退还接口，不扣即无需退。
        if status == 'done':
            # 防重复扣费：若本订单已存在扣费流水（恢复任务/正常完成重复触发、或历史 stuck 订单），跳过
            already = db.scalar(
                select(CreditRecord.id).where(
                    CreditRecord.ref_id == order_id, CreditRecord.scene == 'share_template'
                )
            )
            if already:
                logger.info("share_template 订单 %s 已扣费，跳过重复扣费", order_id)
                return
            # hc 不可用 -> 免积分放行：订单已置 done（生成成功），跳过扣费，功能不受影响
            if not _hc_available(order.user_id):
                logger.info("share_template 订单 %s：hc 不可用，免积分放行（跳过扣费）", order_id)
                return
            try:
                hc_data = deduct_via_hc(
                    user=order.user_id,
                    scene='share_template',
                    cost=order.cost,
                    ref_id=order_id,
                    remark='高级分享模板 · 5积分/次',
                )
            except HCAgentDeductError as exc:
                # 扣费失败：回滚为 pending，交由人工/恢复任务重试；本次不记为已扣，用户未被扣费
                db.execute(update(TemplateOrder).where(TemplateOrder.id == order_id).values(status='pending'))
                db.commit()
                logger.warning("share_template 扣费失败，订单 %s 回退 pending：%s", order_id, exc)
                return
            raw = hc_data.get("remainingPoints") if isinstance(hc_data, dict) else None
            # 扣减接口通常不返余额，回查 userinfo 才是设计来源（见 hc_agent_client.py 文件头）
            remaining = _parse_balance(raw if raw is not None else get_remaining_points(order.user_id))
            db.add(CreditRecord(
                user_id=order.user_id,
                scene='share_template',
                amount=-order.cost,
                ref_id=order_id,
                balance_after=remaining,
                remark='高级分享模板 · 5积分/次',
            ))
            db.commit()


def _current_user() -> str:
    """Authenticated product UUID; no account/email or anonymous fallback."""
    from prism_ext.identity import current_user_id

    return current_user_id()


# ---------------------------------------------------------------------------
# 核心操作
# ---------------------------------------------------------------------------


def _parse_balance(value: Any) -> int:
    """hc 的 remainingPoints 实测是数字字符串，统一转 int；缺失/非法沿用 0。"""
    if value is None or isinstance(value, bool):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def get_balance() -> dict[str, Any]:
    """查询当前积分余额（唯一来源：hc）。

    hc 不可用时进入「免积分模式」：返回 balance=None, available=False, free_mode=True，
    不再退回本地余额表，业务功能不受影响。
    """
    user = _current_user()
    remaining = get_remaining_points(user)
    if remaining is None:
        return {"balance": None, "user": user, "source": "hc_unavailable", "available": False, "free_mode": True}
    return {"balance": remaining, "user": user, "source": "hc", "available": True, "free_mode": False}


def check_balance(scene: str, user: str | None = None) -> dict[str, Any]:
    """操作前校验余额是否够扣（不扣分）。

    余额唯一来源为 hc；hc 不可用时进入「免积分放行」：返回
    ok=True, enough=True, skipped=True，上层据此照常执行业务、不拦截。
    返回 {ok, enough, balance, cost, source, skipped}；未知场景返回 {ok: False, error}。
    """
    if scene not in SCENE_COST:
        return {"ok": False, "error": f"unknown_scene: {scene}"}
    cost = scene_cost(scene)
    u = user or _current_user()
    # hc 不可用 -> 免积分放行（不校验、不拦截）
    if not _hc_available(u):
        return {
            "ok": True,
            "enough": True,
            "balance": None,
            "cost": cost,
            "source": "hc_unavailable",
            "skipped": True,
            "free_mode": True,
            "message": "积分服务(hc)未启用，已切换免积分模式，功能不受影响",
        }
    remaining = get_remaining_points(u)
    return {"ok": True, "enough": remaining >= cost, "balance": remaining, "cost": cost, "source": "hc"}


def deduct(scene: str, ref_id: str = "", remark: str = "", *, user: str | None = None) -> dict[str, Any]:
    """按场景扣分（余额唯一来源：hc）。

    ``user`` 仅在补扣历史欠费时显式传入（离线任务没有登录态 contextvar）；
    正常请求路径仍由 ``_current_user()`` 解析当前登录用户。
    ``ref_id`` 原样写入本地流水用于对账，发给 hc 的 id 由 hc_agent_client 短化。

    调用 hc 积分接口扣减；仅当 hc 扣减成功才写入本地流水（fin_credit_record 留痕，
    不维护任何本地余额表）。若 hc 接口异常 / 返回非 200 code，返回
    {"ok": False, "error": "hc_deduct_failed", "status": ..., "message": ...}，
    交由上层（server.py）按 status 提示错误。
    hc 不可用（未配置 / HC_AGENT_ENABLED=false）时进入「免积分放行」：返回
    {"ok": True, "skipped": True, ...}，不扣费、不写流水，业务照常进行。
    """
    cost = scene_cost(scene)
    if scene not in SCENE_COST:
        return {"ok": False, "error": f"unknown_scene: {scene}"}
    user = _current_user() if user is None else user
    remark = remark or SCENE_NAMES.get(scene, scene)

    # hc 不可用 -> 免积分放行：不扣费、不写流水，业务照常进行
    if not _hc_available(user):
        return {
            "ok": True,
            "skipped": True,
            "balance": None,
            "cost": cost,
            "scene": scene,
            "source": "hc_unavailable",
            "free_mode": True,
        }

    # ---- 调用 hc 接口扣减；异常 / 非正确 code 必须提示错误 ----
    try:
        hc_data = deduct_via_hc(user=user, scene=scene, cost=cost, ref_id=ref_id, remark=remark)
    except HCAgentDeductError as exc:
        return {
            "ok": False,
            "error": "hc_deduct_failed",
            "status": exc.status,
            "code": exc.code,
            "message": str(exc),
        }

    # hc 扣减成功，写入本地操作记录（仅流水留痕，不更新本地余额表）
    raw = hc_data.get("remainingPoints") if isinstance(hc_data, dict) else None
    # 扣减接口通常不返余额，回查 userinfo 才是设计来源（见 hc_agent_client.py 文件头）
    remaining = _parse_balance(raw if raw is not None else get_remaining_points(user))
    db = _get_session()
    try:
        db.add(
            CreditRecord(
                user_id=user,
                scene=scene,
                amount=-cost,
                ref_id=ref_id[:128],
                balance_after=remaining,
                remark=remark[:256],
            )
        )
        db.commit()
    finally:
        db.close()
    return {"ok": True, "balance": remaining, "cost": cost, "scene": scene, "hc": hc_data}


def list_records(page: int = 1, page_size: int = 20) -> dict[str, Any]:
    user = _current_user()
    db = _get_session()
    try:
        stmt = (
            select(CreditRecord)
            .where(CreditRecord.user_id == user)
            .order_by(CreditRecord.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        rows = db.scalars(stmt).all()
        return {
            "page": page,
            "items": [
                {
                    "id": r.id,
                    "scene": r.scene,
                    "scene_name": SCENE_NAMES.get(r.scene, r.scene),
                    "amount": r.amount,
                    "balance_after": r.balance_after,
                    "remark": r.remark,
                    "created_at": r.created_at.strftime("%Y-%m-%d %H:%M:%S"),
                }
                for r in rows
            ],
        }
    finally:
        db.close()
