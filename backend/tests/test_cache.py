from app.clients.cache import TTLCache, cache_key


def test_cache_returns_value_until_it_expires():
    c = TTLCache(":memory:")
    c.set("k", {"a": [1, 2]}, ttl=60, now=1000)
    assert c.get("k", now=1059) == {"a": [1, 2]}
    assert c.get("k", now=1060) is None
    assert c.get("missing", now=1000) is None


def test_cache_key_is_independent_of_param_order():
    assert cache_key("/p", {"b": 2, "a": 1}) == cache_key("/p", {"a": 1, "b": 2}) == "/p?a=1&b=2"
    assert cache_key("/p", None) == "/p"
