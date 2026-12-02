from app.integrations.fatsecret.oauth1 import OAuth1Credentials, build_oauth1_header


def test_oauth1_header_matches_rfc5849_example_signature():
    header = build_oauth1_header(
        method="GET",
        url="http://photos.example.net/photos",
        params={"file": "vacation.jpg", "size": "original"},
        credentials=OAuth1Credentials(
            consumer_key="dpf43f3p2l4k3l03",
            consumer_secret="kd94hf93k423kf44",
            token="nnch734d00sl2jdk",
            token_secret="pfkkdhi9sl3r4s00",
        ),
        nonce="kllo9940pd9333jh",
        timestamp="1191242096",
    )

    assert header.startswith("OAuth ")
    assert 'oauth_consumer_key="dpf43f3p2l4k3l03"' in header
    assert 'oauth_token="nnch734d00sl2jdk"' in header
    assert 'oauth_nonce="kllo9940pd9333jh"' in header
    assert 'oauth_timestamp="1191242096"' in header
    assert 'oauth_signature_method="HMAC-SHA1"' in header
    assert 'oauth_version="1.0"' in header
    assert 'oauth_signature="tR3%2BTy81lMeYAr%2FFid0kMTYa%2FWM%3D"' in header
