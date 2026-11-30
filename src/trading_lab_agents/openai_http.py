"""Bounded single-POST transport for a future explicitly authorized host.

No default connection factory and no environment/network activity on import.
5.9C-A's Researcher/Coordinator do NOT admit this transport. Its wire behavior
is tested using in-memory connection doubles, without opening any socket.
"""

from http.client import HTTPException

from pydantic import SecretStr

from .context import ResearchError
from .openai_researcher import ENVELOPE_LIMIT, WIRE_LIMIT


class OpenAIHTTPTransport:
    def __init__(self, credentials: SecretStr, *, connection_factory):
        if type(credentials) is not SecretStr or not callable(connection_factory):
            raise TypeError("EXPLICIT_CREDENTIAL_AND_CONNECTION_FACTORY_REQUIRED")
        value = credentials.get_secret_value()
        if not value or len(value) > 512 or any(c.isspace() for c in value):
            raise ResearchError("OPENAI_CREDENTIALS_UNAVAILABLE")
        self._credentials, self._factory = credentials, connection_factory
        self.send_attempts = 0
        self.response_received = False

    def __repr__(self):
        return "OpenAIHTTPTransport(credentials=REDACTED; requires external real admission)"

    def post(self, body: bytes, *, timeout_seconds: int):
        if type(body) is not bytes or len(body) > WIRE_LIMIT:
            raise ResearchError("OPENAI_WIRE_INPUT_LIMIT")
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 60:
            raise ResearchError("OPENAI_TIMEOUT_CONFIGURATION_INVALID")
        key = self._credentials.get_secret_value()
        if key.encode() in body:
            raise ResearchError("CREDENTIAL_CONTENT_FORBIDDEN")
        connection = None
        try:
            connection = self._factory("api.openai.com", timeout=timeout_seconds)
            self.send_attempts += 1
            connection.request(
                "POST",
                "/v1/responses",
                body=body,
                headers={
                    "Authorization": "Bearer " + key,
                    "Content-Type": "application/json",
                },
            )
            response = connection.getresponse()
            self.response_received = True
            raw = response.read(ENVELOPE_LIMIT + 1)
            if type(raw) is not bytes or len(raw) > ENVELOPE_LIMIT:
                raise ResearchError("OPENAI_RESPONSE_LIMIT")
            if key.encode() in raw:
                raise ResearchError("CREDENTIAL_CONTENT_FORBIDDEN")
            if type(response.status) is not int or not 100 <= response.status <= 599:
                raise ResearchError("OPENAI_HTTP_STATUS_INVALID")
            return response.status, raw
        except TimeoutError:
            raise TimeoutError("OPENAI_TRANSPORT_TIMEOUT_OUTCOME_UNKNOWN") from None
        except (OSError, HTTPException):
            raise ResearchError("OPENAI_TRANSPORT_UNCERTAIN") from None
        finally:
            if connection is not None:
                try:
                    connection.close()
                except (OSError, HTTPException):
                    raise ResearchError("OPENAI_TRANSPORT_CLOSE_UNCERTAIN") from None
