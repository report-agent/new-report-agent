"""Huawei OBS storage for share images; credentials stay in backend environment."""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlsplit


def enabled() -> bool:
    return os.getenv('OBS_ENABLED', 'false').lower() in ('1', 'true', 'yes')


def upload_share_image(path: str, share_id: str) -> str:
    from obs import ObsClient, PutObjectHeader

    settings = {key: os.getenv(key, '').strip() for key in ('OBS_AK', 'OBS_SK', 'OBS_ENDPOINT', 'OBS_BUCKET', 'OBS_PUBLIC_BASE_URL')}
    if not all(settings[key] for key in ('OBS_AK', 'OBS_SK', 'OBS_ENDPOINT', 'OBS_BUCKET')):
        raise RuntimeError('OBS 配置不完整，请配置后端存储环境变量')
    endpoint = settings['OBS_ENDPOINT']
    if not urlsplit(endpoint).scheme:
        endpoint = 'https://' + endpoint
    public = settings['OBS_PUBLIC_BASE_URL'].rstrip('/')
    if not public:
        parsed = urlsplit(endpoint)
        public = f'{parsed.scheme}://{settings["OBS_BUCKET"]}.{parsed.netloc}'
    if not urlsplit(public).scheme:
        public = 'https://' + public
    prefix = os.getenv('OBS_SHARE_PREFIX', 'financial-daily/share').strip('/')
    key = f'{prefix}/{datetime.now():%Y/%m/%d}/{share_id}.png'
    client = ObsClient(access_key_id=settings['OBS_AK'], secret_access_key=settings['OBS_SK'], server=endpoint)
    try:
        response = client.putFile(settings['OBS_BUCKET'], key, str(Path(path)), headers=PutObjectHeader(contentType='image/png'))
        if not response or response.status >= 300:
            raise RuntimeError('分享图上传 OBS 失败，请稍后重试')
    except RuntimeError:
        raise
    except Exception:
        raise RuntimeError('分享图上传 OBS 失败，请检查存储连接') from None
    finally:
        client.close()
    return public + '/' + quote(key, safe='/')
