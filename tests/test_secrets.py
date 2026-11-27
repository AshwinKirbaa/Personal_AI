from mail_agent.secrets import KeyringSecretStore, MemorySecretStore


def test_memory_secret_store_round_trips_without_string_representation() -> None:
    store = MemorySecretStore()
    store.set("gmail-refresh", "refresh-secret")
    store.set("discord-token", "discord-secret")

    assert store.get("gmail-refresh") == "refresh-secret"
    assert store.get("discord-token") == "discord-secret"
    assert "refresh-secret" not in repr(store)
    assert "discord-secret" not in repr(store)


def test_keyring_store_uses_backend_service_and_key_names() -> None:
    calls: list[tuple[str, ...]] = []

    class Backend:
        def set_password(self, service: str, key: str, value: str) -> None:
            calls.append(("set", service, key, value))

        def get_password(self, service: str, key: str) -> str | None:
            calls.append(("get", service, key))
            return "stored-secret"

        def delete_password(self, service: str, key: str) -> None:
            calls.append(("delete", service, key))

    store = KeyringSecretStore(backend=Backend(), service="PersonalEmailAgent")
    store.set("discord-token", "secret")

    assert store.get("discord-token") == "stored-secret"
    store.delete("discord-token")
    assert calls == [
        ("set", "PersonalEmailAgent", "discord-token", "secret"),
        ("get", "PersonalEmailAgent", "discord-token"),
        ("delete", "PersonalEmailAgent", "discord-token"),
    ]

