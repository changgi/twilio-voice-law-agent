import json
import httpx
import pytest

from app.outbound import place_outbound_call, twiml_url_for


class FakeResponse:
    def __init__(self, status_code=201, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text

    def json(self):
        return self._payload


class FakeClient:
    def __init__(self, response):
        self.response = response
        self.calls = []

    async def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.response


@pytest.mark.asyncio
async def test_place_call_success():
    fake = FakeClient(FakeResponse(201, {"sid": "CA123", "status": "queued"}))
    result = await place_outbound_call(
        account_sid="AC1", auth_token="tok", from_number="+12025550100",
        to_number="+821012345678", twiml_url="https://voice.example.com/twiml",
        client=fake,
    )
    assert result.ok and result.sid == "CA123"
    url, kwargs = fake.calls[0]
    assert "/Accounts/AC1/Calls.json" in url
    assert kwargs["data"]["To"] == "+821012345678"
    assert kwargs["auth"] == ("AC1", "tok")


@pytest.mark.asyncio
async def test_place_call_reports_twilio_error():
    fake = FakeClient(FakeResponse(400, {}, text='{"code":21205}'))
    result = await place_outbound_call(
        account_sid="AC1", auth_token="tok", from_number="+12025550100",
        to_number="+821012345678", twiml_url="https://x/twiml", client=fake,
    )
    assert not result.ok
    assert "twilio_error:400" in result.detail


@pytest.mark.asyncio
async def test_place_call_needs_credentials_and_e164():
    missing = await place_outbound_call(
        account_sid="", auth_token="", from_number="", to_number="+8210",
        twiml_url="https://x/twiml",
    )
    assert missing.detail == "twilio_credentials_missing"

    bad_number = await place_outbound_call(
        account_sid="AC1", auth_token="tok", from_number="+1202", to_number="01012345678",
        twiml_url="https://x/twiml",
    )
    assert bad_number.detail == "to_number_must_be_e164"


def test_twiml_url_for():
    assert twiml_url_for("https://voice.example.com/") == "https://voice.example.com/twiml"
