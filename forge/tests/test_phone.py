from ondemand.phone import FakePhone, Phone, connected_phone, parse_adb_devices, parse_xcdevice


def test_adb_lists_only_ready_devices():
    text = "List of devices attached\nR58M device\nR58N unauthorized\n\n"
    assert parse_adb_devices(text) == ["R58M"]


def test_xcdevice_lists_a_connected_iphone_and_skips_simulators():
    payload = [
        {"name": "iPhone", "simulator": False, "available": True,
         "platform": "com.apple.platform.iphoneos"},
        {"name": "iPhone 16", "simulator": True, "available": True,
         "platform": "com.apple.platform.iphonesimulator"},
    ]
    assert parse_xcdevice(payload) == ["iPhone"]


def test_one_android_phone_is_named():
    phone = connected_phone("List of devices attached\nPixel device\n", [])
    assert phone == Phone("android", "Pixel")


def test_one_iphone_is_named():
    payload = [{"name": "Pournima's iPhone", "simulator": False, "available": True,
                "platform": "com.apple.platform.iphoneos"}]
    assert connected_phone("List of devices attached\n", payload) == Phone("ios", "Pournima's iPhone")


def test_no_phone_is_none():
    assert connected_phone("List of devices attached\n", []) is None


def test_fake_phone_returns_what_the_test_plugged_in():
    assert FakePhone(Phone("ios", "iPhone")).connected() == Phone("ios", "iPhone")
    assert FakePhone(None).connected() is None
