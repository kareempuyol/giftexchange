"""邮件发送模块单元测试（wxcloudrun/emailer.py）——全部 mock，不真发信。"""
import smtplib

import pytest

from wxcloudrun import emailer

QQ_CFG = {
    "host": "smtp.qq.com",
    "port": 465,
    "use_tls": True,
    "username": "sender@qq.com",
    "password": "authcode",
    "sender": "sender@qq.com",
}


class FakeSMTP:
    def __init__(self, host, port, **kwargs):
        self.host = host
        self.port = port
        self.kwargs = kwargs
        self.logged_in = None
        self.sent = []
        self.quit_called = False
        self.tls = False

    def login(self, username, password):
        self.logged_in = (username, password)

    def starttls(self, context=None):
        self.tls = True

    def send_message(self, msg, from_addr=None, to_addrs=None):
        self.sent.append((msg, from_addr, to_addrs))

    def quit(self):
        self.quit_called = True


def test_not_configured():
    ok, reason = emailer.send_email(None, "who@example.com", "s", "b")
    assert ok is False
    assert reason == "smtp not configured"


def test_invalid_recipient(monkeypatch):
    monkeypatch.setattr(emailer, "_cfg", lambda db: QQ_CFG)
    ok, reason = emailer.send_email(None, "not-an-email", "s", "b")
    assert ok is False
    assert reason == "invalid recipient"


def test_send_ssl_465(monkeypatch):
    """465 端口走隐式 SSL，中文主题正常编码，login/send 参数正确"""
    monkeypatch.setattr(emailer, "_cfg", lambda db: QQ_CFG)
    fake = FakeSMTP("smtp.qq.com", 465)
    monkeypatch.setattr(emailer.smtplib, "SMTP_SSL", lambda *a, **k: fake)

    ok, reason = emailer.send_email(None, "to@example.com", "【互送礼物】重置密码验证码", "你的验证码是 123456")
    assert ok is True, reason
    assert fake.logged_in == ("sender@qq.com", "authcode")
    assert fake.quit_called is True
    msg, from_addr, to_addrs = fake.sent[0]
    assert from_addr == "sender@qq.com"
    assert to_addrs == ["to@example.com"]
    assert "To" in msg and msg["To"] == "to@example.com"
    assert "123456" in msg.get_content()


def test_send_starttls_587(monkeypatch):
    """587 端口走 SMTP + STARTTLS"""
    cfg = dict(QQ_CFG, port=587)
    monkeypatch.setattr(emailer, "_cfg", lambda db: cfg)
    fake = FakeSMTP("smtp.qq.com", 587)
    monkeypatch.setattr(emailer.smtplib, "SMTP", lambda *a, **k: fake)

    ok, reason = emailer.send_email(None, "to@example.com", "subject", "body")
    assert ok is True, reason
    assert fake.tls is True, "587 端口应升级 TLS"


def test_auth_failure(monkeypatch):
    monkeypatch.setattr(emailer, "_cfg", lambda db: QQ_CFG)

    def boom(*args, **kwargs):
        raise smtplib.SMTPAuthenticationError(535, b"auth failed")

    monkeypatch.setattr(emailer.smtplib, "SMTP_SSL", boom)
    ok, reason = emailer.send_email(None, "to@example.com", "s", "b")
    assert ok is False
    assert "auth failed" in reason


def test_timeout_degrades(monkeypatch):
    """网络异常/超时不得抛出，必须降级为 (False, reason)"""
    monkeypatch.setattr(emailer, "_cfg", lambda db: QQ_CFG)

    def boom(*args, **kwargs):
        raise TimeoutError("timed out")

    monkeypatch.setattr(emailer.smtplib, "SMTP_SSL", boom)
    ok, reason = emailer.send_email(None, "to@example.com", "s", "b")
    assert ok is False
    assert "TimeoutError" in reason


def test_smtp_configured_flag(monkeypatch):
    monkeypatch.setattr(emailer, "_cfg", lambda db: QQ_CFG)
    assert emailer.smtp_configured(None) is True
    empty = dict(QQ_CFG, host="", password="")
    monkeypatch.setattr(emailer, "_cfg", lambda db: empty)
    assert emailer.smtp_configured(None) is False


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
