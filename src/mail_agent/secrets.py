from typing import Protocol


class SecretStore(Protocol):
    def get(self, key: str) -> str | None: ...
    def set(self, key: str, value: str) -> None: ...
    def delete(self, key: str) -> None: ...


class MemorySecretStore:
    def __init__(self) -> None:
        self._values: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self._values.get(key)

    def set(self, key: str, value: str) -> None:
        self._values[key] = value

    def delete(self, key: str) -> None:
        self._values.pop(key, None)

    def __repr__(self) -> str:
        return f"MemorySecretStore(keys={list(self._values)})"


class KeyringSecretStore:
    def __init__(self, backend=None, service: str = "PersonalEmailAgent") -> None:
        if backend is None:
            import keyring

            backend = keyring
        self._backend = backend
        self._service = service

    def get(self, key: str) -> str | None:
        return self._backend.get_password(self._service, key)

    def set(self, key: str, value: str) -> None:
        self._backend.set_password(self._service, key, value)

    def delete(self, key: str) -> None:
        self._backend.delete_password(self._service, key)

