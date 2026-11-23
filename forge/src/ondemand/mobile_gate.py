"""Decide what a form submit or a validate message is allowed to queue."""

from dataclasses import dataclass

from ondemand.phone import Phone

WEB_POOL = "web"
PHONE_POOL = "phone"
PHONES = {"ios", "android"}


@dataclass(frozen=True)
class JobPlan:
    platform: str
    pool: str
    status: str
    reason: str | None = None


@dataclass(frozen=True)
class Gate:
    kind: str
    message: str
    jobs: tuple[JobPlan, ...]


def gate_form(application: str, platforms: list[str], phone: Phone | None) -> Gate:
    chosen = list(dict.fromkeys(platforms))
    phones = [p for p in chosen if p in PHONES]
    if phones and application == "storefront" and not _phone_matches(phones, phone):
        return Gate("refuse", _wrong_phone(phones, phone), ())
    jobs = []
    for platform in chosen:
        if platform == "desktop":
            jobs.append(JobPlan("desktop", WEB_POOL, "skipped", "Not configured yet"))
        elif platform in PHONES and application != "storefront":
            jobs.append(JobPlan(platform, PHONE_POOL, "skipped", "Mobile is only for Storefront."))
        elif platform in PHONES:
            jobs.append(JobPlan(platform, PHONE_POOL, "queued"))
        elif platform == "web":
            jobs.append(JobPlan("web", WEB_POOL, "queued"))
    return Gate("ok", "", tuple(jobs))


def _phone_matches(phones: list[str], phone: Phone | None) -> bool:
    return phone is not None and phone.platform in phones and phones == [phone.platform]


def _wrong_phone(phones: list[str], phone: Phone | None) -> str:
    asked = " and ".join(phones)
    if phone is None:
        return f"No phone is plugged in. This request asked for {asked}. Nothing was queued."
    return (f"The phone plugged in is {phone.name} ({phone.platform}). "
            f"This request asked for {asked}. Nothing was queued.")


_APPS = {"storefront": "storefront", "overview": "overview", "admin": "settings-hub",
         "settings-hub": "settings-hub"}
_PLATFORMS = {"web", "ios", "android"}


def parse_validate(text: str) -> tuple[str | None, str | None, str]:
    words = text.split()
    platform = words[-1].lower() if words and words[-1].lower() in _PLATFORMS else None
    body = words[:-1] if platform else words
    application = next((_APPS[w.lower()] for w in body if w.lower() in _APPS), None)
    remainder = " ".join(w for w in body if w.lower() not in _APPS)
    return application, platform, remainder


def gate_validate(text: str, phone: Phone | None) -> Gate:
    application, platform, _ = parse_validate(text)
    missing = [name for name, value in (("application", application), ("platform", platform)) if not value]
    if missing:
        return Gate("ask", _ask(missing), ())
    if platform in PHONES and application != "storefront":
        return Gate("skip", "Mobile is only for Storefront.",
                    (JobPlan(platform, PHONE_POOL, "skipped", "Mobile is only for Storefront."),))
    if platform in PHONES and not _phone_matches([platform], phone):
        return Gate("refuse", _wrong_phone([platform], phone), ())
    pool = PHONE_POOL if platform in PHONES else WEB_POOL
    return Gate("ok", "", (JobPlan(platform, pool, "queued"),))


def _ask(missing: list[str]) -> str:
    if missing == ["application", "platform"]:
        return "Which application and platform? For example: `qualityhub validate QH-1000 storefront ios`."
    if missing == ["platform"]:
        return "Which platform? `web`, `ios`, or `android`."
    return "Which application? Storefront, Overview, or Settings Hub."
