"""WeChat OAuth visitor profiles and share-click persistence.

AppSecret and authorization tokens stay server-side. Only the stable visitor
profile and click relations are persisted; access/refresh tokens are discarded.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from datetime import datetime
from urllib.parse import urlencode

import httpx
from sqlalchemy import BigInteger, Column, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint, func, select
from sqlalchemy.dialects.mysql import BIGINT as MYSQL_BIGINT
from sqlalchemy.exc import IntegrityError

from prism_ext import credits as credit_service
from prism_ext.ingest import FinArticle, _Base, _get_session
from prism_ext.share import (
    FinShare,
    FinShareArticle,
    FinShareUnlock,
    _share_base_url,
    load_file_share_report,
)


class FinWechatVisitor(_Base):
    __tablename__ = 'fin_wechat_visitor'
    __table_args__ = (
        UniqueConstraint('app_id', 'openid', name='uq_fin_wechat_visitor_openid'),
        {'comment': '微信授权访客资料'},
    )

    id = Column(Integer, primary_key=True, autoincrement=True, comment='自增主键')
    app_id = Column(String(64), nullable=False, comment='微信公众号 AppID')
    openid = Column(String(128), nullable=False, comment='当前公众号下的用户 OpenID')
    unionid = Column(String(128), default='', nullable=False, comment='微信开放平台 UnionID，可为空字符串')
    nickname = Column(String(255), default='', nullable=False, comment='微信用户昵称')
    avatar = Column(String(1024), default='', nullable=False, comment='微信用户头像地址')
    created_at = Column(DateTime, default=datetime.now, nullable=False, comment='访客资料创建时间')
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, nullable=False, comment='访客资料更新时间')
    last_authorized_at = Column(DateTime, default=datetime.now, nullable=False, comment='最近一次微信授权时间')


class FinShareClick(_Base):
    __tablename__ = 'fin_share_click'
    __table_args__ = (
        Index('ix_fin_share_click_share_time', 'share_id', 'clicked_at'),
        Index('ix_fin_share_click_visitor_article', 'visitor_id', 'share_id', 'article_id', 'clicked_at'),
        {'comment': '分享首页及资讯详情访问点击明细'},
    )

    id = Column(Integer, primary_key=True, autoincrement=True, comment='自增主键')
    share_id = Column(String(32), ForeignKey('fin_share.share_id', ondelete='CASCADE'), nullable=False, comment='分享业务唯一标识')
    visitor_id = Column(Integer, ForeignKey('fin_wechat_visitor.id'), nullable=True, index=True, comment='微信访客 ID，匿名访问为空')
    article_id = Column(
        BigInteger().with_variant(MYSQL_BIGINT(unsigned=True), 'mysql').with_variant(Integer, 'sqlite'),
        ForeignKey('fin_article.id'), nullable=True, comment='资讯文章 ID，分享首页访问为空',
    )
    clicked_at = Column(DateTime, default=datetime.now, nullable=False, index=True, comment='分享页或资讯详情打开时间')


def oauth_enabled() -> bool:
    return bool(os.getenv('WECHAT_APP_ID') and os.getenv('WECHAT_APP_SECRET'))


def oauth_force_popup() -> bool:
    """测试开关：每次打开分享都重新授权，并请求微信显示授权确认页。"""
    return (os.getenv('WECHAT_OAUTH_FORCE_POPUP') or '').strip().lower() in {'1', 'true', 'yes', 'on'}


def _secret() -> bytes:
    value = os.getenv('WECHAT_STATE_SECRET') or os.getenv('WECHAT_APP_SECRET') or ''
    if not value:
        raise RuntimeError('未配置微信授权密钥')
    return value.encode('utf-8')


def _pack(data: dict) -> str:
    payload = base64.urlsafe_b64encode(json.dumps(data, separators=(',', ':')).encode('utf-8')).rstrip(b'=').decode('ascii')
    signature = hmac.new(_secret(), payload.encode('ascii'), hashlib.sha256).hexdigest()
    return f'{payload}.{signature}'


def _unpack(value: str, max_age: int) -> dict | None:
    try:
        payload, signature = value.split('.', 1)
        expected = hmac.new(_secret(), payload.encode('ascii'), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            return None
        data = json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))
        if not isinstance(data, dict) or int(data.get('exp') or 0) < int(time.time()):
            return None
        if int(data.get('iat') or 0) + max_age < int(time.time()):
            return None
        return data
    except (ValueError, TypeError, RuntimeError, json.JSONDecodeError):
        return None


def public_share_url(share_id: str) -> str:
    """微信实际回跳的公开分享地址，同时用于计算访客 Cookie 的 Path。"""
    # 优先使用显式配置：含 {share_id} 时直接替换，否则作为站点前缀自动补分享路径。
    callback_template = (os.getenv('WECHAT_OAUTH_CALLBACK_URL') or '').strip()
    if '{share_id}' in callback_template:
        return callback_template.replace('{share_id}', share_id)
    return f'{callback_template.rstrip("/") or _share_base_url()}/share/{share_id}'


def _share_exists(share_id: str, db) -> bool:
    """Accept both persisted DB shares and legacy file-only shares.

    Older daily reports were written to ``.deer-flow/share/*.json`` before
    ``fin_share`` became the source of truth.  They are still valid public
    pages, so the WeChat authorization entry point must not reject them merely
    because they have no relational row yet.
    """
    if db.scalar(select(FinShare.id).where(FinShare.share_id == share_id)) is not None:
        return True
    return load_file_share_report(share_id) is not None


def build_authorization_url(share_id: str) -> str:
    if not oauth_enabled():
        raise RuntimeError('微信网页授权尚未配置')
    with _get_session() as db:
        if not _share_exists(share_id, db):
            raise LookupError('分享不存在')
    now = int(time.time())
    state = _pack({'share_id': share_id, 'iat': now, 'exp': now + 600})
    callback = public_share_url(share_id)
    query_data = {
        'appid': os.getenv('WECHAT_APP_ID'),
        'redirect_uri': callback,
        'response_type': 'code',
        'scope': 'snsapi_userinfo',
        'state': state,
    }
    if oauth_force_popup():
        query_data['forcePopup'] = 'true'
    query = urlencode(query_data)
    return f'https://open.weixin.qq.com/connect/oauth2/authorize?{query}#wechat_redirect'


def _wechat_get(url: str) -> dict:
    try:
        response = httpx.get(url, timeout=10)
        response.raise_for_status()
        data = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise RuntimeError('微信服务暂时不可用，请稍后重试') from exc
    if not isinstance(data, dict):
        raise RuntimeError('微信服务返回格式异常')
    if data.get('errcode'):
        raise RuntimeError(f"微信授权失败 [{data['errcode']}] {data.get('errmsg') or ''}".strip())
    return data


def complete_wechat_auth(code: str, state: str) -> dict:
    data = _unpack(state, 600)
    share_id = str((data or {}).get('share_id') or '')
    if not code or not share_id:
        raise ValueError('微信授权状态无效或已过期，请重新打开分享链接')
    app_id = os.getenv('WECHAT_APP_ID') or ''
    token_query = urlencode({'appid': app_id, 'secret': os.getenv('WECHAT_APP_SECRET') or '', 'code': code, 'grant_type': 'authorization_code'})
    token = _wechat_get(f'https://api.weixin.qq.com/sns/oauth2/access_token?{token_query}')
    openid = str(token.get('openid') or '')
    access_token = str(token.get('access_token') or '')
    if not openid or not access_token:
        raise RuntimeError('微信授权未返回有效身份')
    if str(token.get('is_snapshotuser') or '') == '1':
        # 快照页返回的是虚拟账号，不作为真实访客入库，也不拉取其虚拟头像昵称。
        return {'share_id': share_id, 'visitor': None, 'snapshot': True}
    user_query = urlencode({'access_token': access_token, 'openid': openid, 'lang': 'zh_CN'})
    profile = _wechat_get(f'https://api.weixin.qq.com/sns/userinfo?{user_query}')
    with _get_session() as db:
        record = db.scalar(select(FinShare).where(FinShare.share_id == share_id))
        if record is None and load_file_share_report(share_id) is None:
            raise LookupError('分享不存在')
        visitor = db.scalar(select(FinWechatVisitor).where(FinWechatVisitor.app_id == app_id, FinWechatVisitor.openid == openid))
        if visitor is None:
            visitor = FinWechatVisitor(app_id=app_id, openid=openid)
            db.add(visitor)
        visitor.unionid = str(profile.get('unionid') or token.get('unionid') or '')[:128]
        visitor.nickname = str(profile.get('nickname') or '')[:255]
        visitor.avatar = str(profile.get('headimgurl') or '')[:1024]
        visitor.last_authorized_at = datetime.now()
        db.commit()
        db.refresh(visitor)
        return {'share_id': share_id, 'visitor': visitor}


def issue_visitor_cookie(visitor_id: int) -> str:
    now = int(time.time())
    return _pack({'visitor_id': visitor_id, 'iat': now, 'exp': now + 30 * 86400})


def visitor_id_from_cookie(value: str | None) -> int | None:
    if not value:
        return None
    data = _unpack(value, 30 * 86400)
    visitor_id = (data or {}).get('visitor_id')
    return visitor_id if isinstance(visitor_id, int) and visitor_id > 0 else None


def record_click(share_id: str, visitor_id: int | None = None, article_id: int | None = None) -> None:
    """Record one identified WeChat visitor's share-page or article-detail open."""
    if visitor_id is None:
        return
    with _get_session() as db:
        if db.scalar(select(FinShare.id).where(FinShare.share_id == share_id)) is None:
            raise LookupError('分享不存在')
        if article_id is not None:
            related = db.scalar(
                select(FinShareArticle.id)
                .join(FinArticle, FinArticle.id == FinShareArticle.article_id)
                .where(
                    FinShareArticle.share_id == share_id, FinShareArticle.article_id == article_id,
                    FinArticle.is_deleted == 0,
                )
            )
            if related is None:
                raise LookupError('资讯不存在或不属于该分享')
        if db.get(FinWechatVisitor, visitor_id) is None:
            return
        db.add(FinShareClick(share_id=share_id, visitor_id=visitor_id, article_id=article_id))
        db.commit()


def share_stats(share_id: str, owner_user_id: str) -> dict:
    with _get_session() as db:
        record = db.scalar(select(FinShare).where(FinShare.share_id == share_id))
        if record is None or record.owner_user_id != owner_user_id:
            raise LookupError('分享不存在')
        # 点击只统计资讯详情打开；首页记录仅用于识别授权微信访客。
        share_opens = (FinShareClick.share_id == share_id, FinShareClick.article_id.is_(None))
        article_opens = (
            FinShareClick.share_id == share_id, FinShareClick.article_id.is_not(None),
            FinShareClick.visitor_id.is_not(None),
        )
        click_count = db.scalar(select(func.count(FinShareClick.id)).where(*article_opens)) or 0
        visitor_count = db.scalar(select(func.count(func.distinct(FinShareClick.visitor_id))).where(*share_opens)) or 0
        rows = db.execute(
            select(
                FinWechatVisitor.id, FinWechatVisitor.nickname, FinWechatVisitor.avatar,
                func.count(FinShareClick.article_id), func.max(FinShareClick.clicked_at),
            )
            .join(FinShareClick, FinShareClick.visitor_id == FinWechatVisitor.id)
            .where(FinShareClick.share_id == share_id)
            .group_by(FinWechatVisitor.id, FinWechatVisitor.nickname, FinWechatVisitor.avatar)
            .order_by(func.max(FinShareClick.clicked_at).desc())
        ).all()
        share_count = db.scalar(select(func.count(FinShare.id)).where(FinShare.owner_user_id == owner_user_id)) or 0
        article_titles = db.scalars(
            select(FinArticle.title)
            .join(FinShareArticle, FinShareArticle.article_id == FinArticle.id)
            .where(FinShareArticle.share_id == share_id)
            .order_by(FinShareArticle.sort_order)
        ).all()
        return {
            'share_id': share_id, 'title': record.title, 'share_url': record.share_url,
            'image_url': record.image_url or None, 'created_at': record.created_at.isoformat(),
            'items': article_titles,
            'share_count': share_count, 'click_count': click_count, 'visitor_count': visitor_count,
            'clicks': [
                {'visitor_id': row[0], 'nickname': row[1], 'avatar': row[2], 'times': row[3],
                 'last_clicked_at': row[4].isoformat() if row[4] else ''}
                for row in rows
            ],
        }


def visitor_article_stats(share_id: str, owner_user_id: str, visitor_id: int) -> dict:
    """Owner-only article open history for a visitor who has opened this share page."""
    with _get_session() as db:
        record = db.scalar(select(FinShare).where(FinShare.share_id == share_id))
        if record is None or record.owner_user_id != owner_user_id:
            raise LookupError('分享不存在')
        visitor = db.scalar(
            select(FinWechatVisitor)
            .join(FinShareClick, FinShareClick.visitor_id == FinWechatVisitor.id)
            .where(
                FinShareClick.share_id == share_id, FinShareClick.visitor_id == visitor_id,
                FinShareClick.article_id.is_(None),
            )
        )
        if visitor is None:
            raise LookupError('访客不存在')
        rows = db.execute(
            select(
                FinArticle.id, FinArticle.title, FinShareArticle.category,
                func.count(FinShareClick.id), func.max(FinShareClick.clicked_at),
            )
            .join(FinShareClick, FinShareClick.article_id == FinArticle.id)
            .join(FinShareArticle, (FinShareArticle.article_id == FinArticle.id) & (FinShareArticle.share_id == share_id))
            .where(FinShareClick.share_id == share_id, FinShareClick.visitor_id == visitor_id)
            .group_by(FinArticle.id, FinArticle.title, FinShareArticle.category)
            .order_by(func.count(FinShareClick.id).desc(), func.max(FinShareClick.clicked_at).desc(), FinArticle.id)
        ).all()
        return {
            'visitor': {'visitor_id': visitor.id, 'nickname': visitor.nickname, 'avatar': visitor.avatar},
            'items': [
                {'article_id': row[0], 'title': row[1], 'category': row[2], 'click_count': row[3],
                 'last_clicked_at': row[4].isoformat() if row[4] else ''}
                for row in rows
            ],
            'article_click_count': sum(row[3] for row in rows),
        }


def _unlock_date() -> str:
    return datetime.now().date().isoformat()


def _has_unlock(rows: list[FinShareUnlock], share_id: str, today: str) -> bool:
    return any(
        (row.mode == 'single' and row.share_id == share_id and row.unlock_date == today)
        or (row.mode == 'day' and row.scope_key == today)
        for row in rows
    )


def unlock_share(owner_user_id: str, share_id: str, mode: str) -> dict:
    """Charge and persist access for one share or all shares on the current day."""
    if mode not in {'single', 'day'}:
        raise ValueError('解锁方式不正确')
    today = _unlock_date()
    with _get_session() as db:
        record = db.scalar(select(FinShare).where(FinShare.share_id == share_id))
        if record is None or record.owner_user_id != owner_user_id:
            raise LookupError('分享不存在')
        rows = db.scalars(select(FinShareUnlock).where(FinShareUnlock.owner_user_id == owner_user_id)).all()
        already_unlocked = (
            any(row.mode == 'day' and row.scope_key == today for row in rows)
            if mode == 'day' else _has_unlock(rows, share_id, today)
        )
        if already_unlocked:
            return {'ok': True, 'already_unlocked': True, 'mode': mode, 'share_id': share_id, 'unlock_date': today}
        scene = 'share_single' if mode == 'single' else 'share_day'
        # Including the date lets a single share be purchased again on a later day
        # without changing the existing table's unique constraint.
        scope_key = f'{share_id}:{today}' if mode == 'single' else today
        payment = credit_service.deduct(
            scene, ref_id=f'{scene}:{scope_key}',
            remark='分享统计·本条当日解锁' if mode == 'single' else '分享统计·当日不限次',
        )
        if not payment.get('ok'):
            return payment
        db.add(FinShareUnlock(
            owner_user_id=owner_user_id, share_id=share_id, mode=mode,
            scope_key=scope_key, unlock_date=today,
        ))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return {'ok': True, 'already_unlocked': True, 'mode': mode, 'share_id': share_id, 'unlock_date': today}
        return {
            **payment, 'ok': True, 'already_unlocked': False, 'mode': mode,
            'share_id': share_id, 'unlock_date': today,
        }


def list_shares(owner_user_id: str, limit: int = 50) -> list[dict]:
    with _get_session() as db:
        records = db.scalars(
            select(FinShare).where(FinShare.owner_user_id == owner_user_id)
            .order_by(FinShare.created_at.desc(), FinShare.id.desc()).limit(limit)
        ).all()
        share_count = db.scalar(select(func.count(FinShare.id)).where(FinShare.owner_user_id == owner_user_id)) or 0
        unlock_rows = db.scalars(select(FinShareUnlock).where(FinShareUnlock.owner_user_id == owner_user_id)).all()
        today = _unlock_date()
        day_pass = any(row.mode == 'day' and row.scope_key == today for row in unlock_rows)
        items = []
        for record in records:
            share_opens = (FinShareClick.share_id == record.share_id, FinShareClick.article_id.is_(None))
            article_opens = (
                FinShareClick.share_id == record.share_id, FinShareClick.article_id.is_not(None),
                FinShareClick.visitor_id.is_not(None),
            )
            click_count = db.scalar(select(func.count(FinShareClick.id)).where(*article_opens)) or 0
            visitor_count = db.scalar(select(func.count(func.distinct(FinShareClick.visitor_id))).where(*share_opens)) or 0
            items.append({
                'share_id': record.share_id, 'title': record.title, 'summary': record.summary or '',
                'share_url': record.share_url, 'image_url': record.image_url or None,
                'template': record.template, 'created_at': record.created_at.isoformat(),
                'share_count': share_count, 'click_count': click_count, 'visitor_count': visitor_count,
                'owner_user_id': record.owner_user_id,
                'unlocked': _has_unlock(unlock_rows, record.share_id, today), 'day_pass': day_pass,
            })
        return items
