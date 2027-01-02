import datetime as dt

import cfb_results_cache as crc


def test_january_bowls_belong_to_last_season():
    assert crc.current_season(dt.date(2027, 1, 2)) == 2026
    assert crc.current_season(dt.date(2027, 7, 31)) == 2026


def test_august_starts_the_new_season():
    assert crc.current_season(dt.date(2027, 8, 1)) == 2027
    assert crc.current_season(dt.date(2026, 12, 31)) == 2026
