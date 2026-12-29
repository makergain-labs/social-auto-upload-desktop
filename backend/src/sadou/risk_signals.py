"""把平台的风控提示认出来，归到一份固定名单里。

名单是固定的：界面、上报和状态服务都只使用这些名字，不会带上原文。
"""

from __future__ import annotations

import re

# 软件自己能看到的信号
DETECTED_SIGNALS = (
    "rate_limited",
    "account_restricted",
    "captcha",
    "sms_code",
    "content_rejected",
)
# 发布之后由用户告诉我们的信号
USER_SIGNALS = ("no_views", "removed", "warned", "account_limited")

RISK_SIGNALS = DETECTED_SIGNALS + USER_SIGNALS

# 遇到这些信号后，同一个账号后面排队的投稿先停下来，等用户确认再继续
PAUSE_SIGNALS = frozenset({"rate_limited", "account_restricted"})

_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "rate_limited",
        re.compile(
            r"频繁|频率|发布(?:次数|数量).{0,6}(?:上限|限制)|投稿(?:次数|数量).{0,6}(?:上限|限制)|限流"
            r"|too many requests|rate.?limit|\b429\b|\b21566\b",
            re.IGNORECASE,
        ),
    ),
    (
        "content_rejected",
        re.compile(r"未通过审核|审核(?:不通过|未通过|失败)|内容(?:违规|涉嫌违规)|作品(?:违规|涉嫌违规)", re.IGNORECASE),
    ),
    (
        "account_restricted",
        re.compile(
            r"账号.{0,6}(?:异常|封禁|被封|受限|被限制|禁言|冻结)|(?:禁止|暂停|限制)(?:投稿|发布|发文)"
            r"|account.{0,20}(?:suspended|restricted|locked|disabled)|\brestricted\b",
            re.IGNORECASE,
        ),
    ),
    ("sms_code", re.compile(r"短信验证|短信.{0,4}验证码|手机验证码", re.IGNORECASE)),
    (
        "captcha",
        re.compile(r"captcha|滑块|安全验证|人机验证|验证码|风控|\bchallenge\b|\b412\b", re.IGNORECASE),
    ),
)


def detect_risk_signal(text: str | None) -> str | None:
    """从平台提示里认出风控信号；认不出返回 None。"""
    if not text:
        return None
    for signal, pattern in _PATTERNS:
        if pattern.search(text):
            return signal
    return None


def clean_risk_signal(value: str | None) -> str | None:
    text = str(value or "").strip().lower()
    return text if text in RISK_SIGNALS else None
