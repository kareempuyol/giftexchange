"""邮件发送模块（SMTP）。

配置来源：app_settings 的 smtp_* 六项（Admin 设置页/接口写入）：
  smtp_host / smtp_port / smtp_use_tls / smtp_username / smtp_password / smtp_sender

设计约束（与物流查询一致）：
- 外网调用硬超时，绝不长时间阻塞请求线程
- 任何异常（未配置/认证失败/超时/DNS）一律降级为 (False, 原因)，不抛到路由层
- 未配置时返回明确原因，调用方据此决定是否记录日志
"""
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

SMTP_TIMEOUT_SECONDS = 10


def _cfg(db):
    """读取 SMTP 配置（缺失返回空串）。"""
    from wxcloudrun.helpers import setting_value

    def _v(key):
        try:
            return str(setting_value(db, key) or "").strip()
        except Exception:
            return ""

    port_raw = _v("smtp_port") or "465"
    try:
        port = int(port_raw)
    except ValueError:
        port = 465
    return {
        "host": _v("smtp_host"),
        "port": port,
        "use_tls": _v("smtp_use_tls").lower() not in ("false", "0", "off", "no"),
        "username": _v("smtp_username"),
        "password": _v("smtp_password"),
        "sender": _v("smtp_sender") or _v("smtp_username"),
    }


def smtp_configured(db) -> bool:
    """SMTP 是否已配置（host + username + password 齐全）。"""
    c = _cfg(db)
    return bool(c["host"] and c["username"] and c["password"])


def _ssl_context():
    """SSL context：优先 certifi（本机 Python 可能无系统 CA）。"""
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        try:
            return ssl.create_default_context()
        except Exception:
            return None


def send_email(db, to_addr, subject, body, *, reply_to=None):
    """发送纯文本邮件。返回 (ok, detail)。

    - ok=True：SMTP 已接受
    - ok=False：detail 说明原因（smtp not configured / auth failed / timeout / ...）
    """
    to_addr = str(to_addr or "").strip()
    if not to_addr or "@" not in to_addr:
        return False, "invalid recipient"
    c = _cfg(db)
    if not (c["host"] and c["username"] and c["password"]):
        return False, "smtp not configured"

    msg = EmailMessage()
    msg["Subject"] = subject  # EmailMessage 会自动做非 ASCII 头编码
    msg["From"] = formataddr(("互送礼物", c["sender"]))
    msg["To"] = to_addr
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=c["sender"].split("@")[-1] or "localhost")
    if reply_to:
        msg["Reply-To"] = reply_to
    msg.set_content(body)

    ctx = _ssl_context()
    client = None
    try:
        if c["port"] == 465:
            # 465 = 隐式 SSL（QQ/163 常用）
            client = smtplib.SMTP_SSL(c["host"], c["port"], timeout=SMTP_TIMEOUT_SECONDS, context=ctx)
        else:
            client = smtplib.SMTP(c["host"], c["port"], timeout=SMTP_TIMEOUT_SECONDS)
            if c["use_tls"]:
                client.starttls(context=ctx)
        client.login(c["username"], c["password"])
        client.send_message(msg, from_addr=c["sender"], to_addrs=[to_addr])
        return True, ""
    except smtplib.SMTPAuthenticationError as exc:
        return False, f"auth failed: {exc.smtp_code}"
    except smtplib.SMTPException as exc:
        return False, f"smtp error: {type(exc).__name__}"
    except Exception as exc:  # 超时/DNS/SSL 等
        return False, f"{type(exc).__name__}: {exc}"[:200]
    finally:
        if client is not None:
            try:
                client.quit()
            except Exception:
                pass
