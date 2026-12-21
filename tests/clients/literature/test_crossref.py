"""Public DOI lookup preserves provider ordering and request boundaries."""

from pathlib import Path
from threading import Event

import httpx
import pytest

from rehab_agent.clients.http import OperationCancelledError
from rehab_agent.clients.literature import LiteratureClient
from rehab_agent.storage.db import RehabDatabase


@pytest.mark.parametrize("cancel", [True, False])
def test_crossref_fallback_after_empty_pubmed(tmp_path: Path, cancel: bool) -> None:
    signal = Event()
    hosts: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        if request.url.host == "eutils.ncbi.nlm.nih.gov":
            assert request.url.params["email"] == "test@example.org"
            assert request.url.params["term"] == '"10.1000/example"[AID]'
            if cancel:
                signal.set()
            return httpx.Response(200, json={"esearchresult": {"idlist": []}})
        assert not request.url.query
        assert request.url.raw_path == b"/works/10.1000%2Fexample"
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        client = LiteratureClient(
            RehabDatabase(tmp_path / "rehab.db"),
            http_client=http,
            ncbi_email="test@example.org",
            cancel_signal=signal,
        )
        if cancel:
            with pytest.raises(OperationCancelledError):
                client.fetch_paper("10.1000/example")
            assert hosts == ["eutils.ncbi.nlm.nih.gov"]
        else:
            assert client.fetch_paper("10.1000/example") is None
            assert hosts == ["eutils.ncbi.nlm.nih.gov", "api.crossref.org"]
        assert not http.is_closed
