"""Column names across naming styles: match keys for joins, and a source-learned vocabulary
that splits glued names back into words for the grouping rules."""

import pytest

from harness.knowledge.grouping import RULE_WORDS
from harness.knowledge.naming import Vocabulary, has_boundaries, match_key, split_words

# a source that mixes styles, like the warehouse: snake_case masters, camelCase flattened
# fields, and raw tables with glued lower-case names
NAMES = [
    "fc_code", "fc_name", "app_status", "app_status_code", "order_type", "return_order_type",
    "vehicle_id", "vehicle_type", "driver_id", "customer_city", "is_active", "created_at",
    "delivery_vehicle", "shipment_id", "recent_status", "pickup_vehicletype",
    "deliveredshipmentsdetails_hdDeliveredShipmentsVolumn", "raw_payload", "to_location",
    # glued names: they teach nothing, they get split
    "fccode", "appstatuscode", "ordertype", "returnordertype", "vehicleid", "driverid",
    "customercity", "isactive", "deliveryvehicletype", "shipmentrecentstatuscode",
]  # fmt: skip
VOCABULARY = Vocabulary.learn(NAMES, RULE_WORDS)


@pytest.mark.parametrize(
    ("name", "key"),
    [("fc_code", "fccode"), ("fcCode", "fccode"), ("FC_CODE", "fccode"), ("FC-Code", "fccode"),
     ("fccode", "fccode"), ("trip_id_2", "tripid2")],
)  # fmt: skip
def test_match_keys_ignore_style(name: str, key: str) -> None:
    assert match_key(name) == key


def test_words_a_name_shows_on_its_own() -> None:
    assert split_words("hdDeliveredShipmentsVolumn") == ["hd", "delivered", "shipments", "volumn"]
    assert split_words("FC_CODE") == ["fc", "code"]
    assert split_words("LOGONID") == ["logonid"]
    assert has_boundaries("fcCode")
    assert has_boundaries("fc_code")
    assert not has_boundaries("fccode")


@pytest.mark.parametrize(
    ("name", "canonical"),
    [
        ("fccode", "fc_code"),
        ("appstatuscode", "app_status_code"),
        ("returnordertype", "return_order_type"),
        ("vehicleid", "vehicle_id"),
        ("customercity", "customer_city"),
        ("isactive", "is_active"),
        ("deliveryvehicletype", "delivery_vehicle_type"),  # "vehicletype" was learned glued
        ("shipmentrecentstatuscode", "shipment_recent_status_code"),
        ("toid", "to_id"),  # four letters are enough to split (the source knows "to")
        ("prnumber", "pr_number"),  # an unknown prefix stays together
        ("zzqx", "zzqx"),  # nothing known in it: left whole
        # names that show their words are never re-split
        ("fc_code", "fc_code"),
        ("raw_payload", "raw_payload"),  # payload is a rule word: not pay + load
        ("hdDeliveredShipmentsVolumn", "hd_delivered_shipments_volumn"),  # not deliver + ed
        ("city", "city"),
        ("vehicles", "vehicles"),  # a plural of a known word is one word, not vehicle + s
    ],
)
def test_glued_names_split_into_the_sources_words(name: str, canonical: str) -> None:
    assert VOCABULARY.canonical(name) == canonical


def test_glued_compounds_are_not_learned_as_words() -> None:
    assert "vehicletype" not in VOCABULARY  # learned from pickup_vehicletype, then dropped
    assert "vehicle" in VOCABULARY
    assert "payload" in VOCABULARY  # a rule word stays even though pay + load are known
