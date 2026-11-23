from ondemand.catalog import areas, load_catalog
from ondemand.mobile_catalog import behave_command, catalog_select


def test_messaging_ios_uses_the_stored_tag_and_staging():
    catalog = load_catalog()
    area = next(a for a in areas(catalog, "messaging", "storefront") if a.id == "messaging")
    select = catalog_select(area.sources["mobile"])
    command, env = behave_command(select, "ios")
    assert select == "@messaging"
    assert command == ["behave", "--tags", "@messaging"]
    assert env == {"PLATFORM": "ios", "ENVIRONMENT": "staging"}
