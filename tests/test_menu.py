from deploy import menu


def test_menu_preserves_existing_commands(monkeypatch):
    old = {"command": "chart", "description": "Progress"}
    saved = [old, {"command": "code", "description": "Private"}]
    updates = []

    def telegram(method, **body):
        if method == "setMyCommands":
            saved[:] = body["commands"]
            updates.append(method)
        else:
            assert method == "getMyCommands"
            return saved.copy()

    monkeypatch.setattr(menu.client, "api", telegram)
    menu.publish()
    menu.publish()
    assert updates == ["setMyCommands"]
    assert old in saved
    assert {item["command"] for item in saved} == set(menu.COMMANDS) | {"chart"}
