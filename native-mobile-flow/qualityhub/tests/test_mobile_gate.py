import pytest
from fastapi.testclient import TestClient

from ondemand.app import create_app, run_key_for
from ondemand.catalog import (
    APPLICATIONS,
    PLATFORM_NAMES,
    REVIEW_CHANNEL_ID,
    areas,
    catalog_platform,
    load_catalog,
)
from ondemand.mobile_gate import gate_form, gate_validate
from ondemand.phone import FakePhone, Phone
from test_canary_poc import selection, service as service_helper


def test_storefront_offers_web_ios_android_and_desktop():
    assert APPLICATIONS["storefront"][1] == ("web", "ios", "android", "desktop")
    assert APPLICATIONS["overview"][1] == ("web",)
    assert APPLICATIONS["settings-hub"][1] == ("web",)
    assert set(PLATFORM_NAMES) >= {"web", "ios", "android", "desktop"}


def test_ios_and_android_read_the_mobile_catalog_sources():
    assert catalog_platform("ios") == "mobile"
    assert catalog_platform("android") == "mobile"
    assert catalog_platform("web") == "web"
    catalog = load_catalog()
    messaging = next(a for a in areas(catalog, "messaging", "storefront") if a.id == "messaging")
    assert messaging.runnable_on("ios")
    assert messaging.runnable_on("android")
    assert not messaging.runnable_on("desktop")


def test_wrong_phone_creates_no_jobs_and_names_the_connected_phone():
    gate = gate_form("storefront", ["ios"], Phone("android", "Pixel"))
    assert gate.kind == "refuse"
    assert gate.jobs == ()
    assert "Pixel" in gate.message and "android" in gate.message


def test_no_phone_creates_no_jobs():
    gate = gate_form("storefront", ["android"], None)
    assert gate.kind == "refuse" and gate.jobs == ()
    assert "No phone is plugged in" in gate.message


def test_web_with_the_wrong_phone_refuses_the_whole_submit():
    gate = gate_form("storefront", ["web", "ios"], Phone("android", "Pixel"))
    assert gate.kind == "refuse" and gate.jobs == ()


def test_matching_phone_queues_the_phone_and_web_can_be_queued_too():
    gate = gate_form("storefront", ["web", "ios"], Phone("ios", "iPhone"))
    assert gate.kind == "ok"
    assert [(j.platform, j.pool, j.status) for j in gate.jobs] == [
        ("web", "web", "queued"),
        ("ios", "phone", "queued"),
    ]


def test_desktop_is_skipped_and_web_still_queues():
    gate = gate_form("storefront", ["web", "desktop"], None)
    assert gate.kind == "ok"
    desktop = next(j for j in gate.jobs if j.platform == "desktop")
    assert desktop.status == "skipped" and desktop.reason == "Not configured yet"
    assert any(j.platform == "web" and j.status == "queued" for j in gate.jobs)


def test_a_phone_on_overview_is_skipped_and_web_still_queues():
    gate = gate_form("overview", ["web", "ios"], Phone("ios", "iPhone"))
    assert gate.kind == "ok"
    phone = next(j for j in gate.jobs if j.platform == "ios")
    assert phone.status == "skipped" and phone.reason == "Mobile is only for Storefront."
    assert any(j.platform == "web" and j.status == "queued" for j in gate.jobs)


@pytest.fixture
def service():
    return service_helper


def test_start_page_creates_nothing_until_submit(tmp_path, service):
    svc, _, _ = service(tmp_path)
    svc.phone = FakePhone(Phone("android", "Pixel"))
    form_ts = svc.post_form()
    app = create_app(svc, signing_secret="s", run_secret="rs", requester_id="U1")
    client = TestClient(app)
    key = run_key_for("rs", form_ts)

    page = client.get(f"/run?ts={form_ts}&key={key}")
    assert page.status_code == 200
    assert "iOS" in page.text and "Android" in page.text and "Desktop" in page.text
    assert svc.store.get_public("QH-1001") is None

    refused = client.post("/run", data={"ts": form_ts, "key": key, "platforms": "ios"})
    assert refused.status_code == 400
    assert "Pixel" in refused.text
    assert svc.store.get_public("QH-1001") is None

    refused_web = client.post("/run", data={"ts": form_ts, "key": key, "platforms": ["web", "ios"]})
    assert refused_web.status_code == 400
    assert svc.store.get_public("QH-1001") is None


def test_web_and_matching_ios_queues_the_phone_beside_web(tmp_path, service):
    svc, _, _ = service(tmp_path)
    svc.phone = FakePhone(Phone("ios", "iPhone"))
    result = svc.run_from_form(
        "U1", REVIEW_CHANNEL_ID, svc.post_form(), selection(platforms=["web", "ios"]),
    )
    assert result.error is None
    request = svc.store.get_public("QH-1001")
    assert request is not None
    assert [(job.platform, job.pool, job.status) for job in svc.store.jobs(request.id)] == [
        ("web", "web", "running"),
        ("ios", "phone", "queued"),
    ]


def test_ios_only_with_matching_phone_stays_queued(tmp_path, service):
    svc, _, _ = service(tmp_path)
    svc.phone = FakePhone(Phone("ios", "iPhone"))
    result = svc.run_from_form(
        "U1", REVIEW_CHANNEL_ID, svc.post_form(), selection(platforms=["ios"]),
    )
    assert result.error is None
    request = svc.store.get_public("QH-1001")
    assert request is not None and request.status == "queued"
    jobs = svc.store.jobs(request.id)
    assert [(job.platform, job.pool, job.status) for job in jobs] == [("ios", "phone", "queued")]
    assert jobs[0].pipeline_id is None


def test_validate_asks_once_when_the_platform_or_application_is_missing():
    missing_platform = gate_validate("MES-5235 storefront", Phone("ios", "iPhone"))
    assert missing_platform.kind == "ask" and missing_platform.jobs == ()
    assert "platform" in missing_platform.message

    missing_app = gate_validate("MES-5235 ios", Phone("ios", "iPhone"))
    assert missing_app.kind == "ask" and "application" in missing_app.message

    both = gate_validate("MES-5235", None)
    assert both.kind == "ask" and both.message.count("?") == 1


def test_validate_queues_only_the_named_platform():
    gate = gate_validate("MES-5235 storefront ios", Phone("ios", "iPhone"))
    assert gate.kind == "ok"
    assert [(j.platform, j.status) for j in gate.jobs] == [("ios", "queued")]


def test_validate_refuses_a_phone_that_is_not_plugged_in():
    gate = gate_validate("MES-5235 storefront android", Phone("ios", "iPhone"))
    assert gate.kind == "refuse" and gate.jobs == ()
    assert "iPhone" in gate.message


def test_validate_skips_a_phone_outside_storefront_and_adds_no_web_job():
    gate = gate_validate("MES-5235 overview ios", Phone("ios", "iPhone"))
    assert gate.kind == "skip"
    assert [j.platform for j in gate.jobs] == ["ios"]
    assert gate.jobs[0].status == "skipped"
    assert "Storefront" in gate.jobs[0].reason
