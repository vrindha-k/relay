"""Exercise the default local demo. Run with the backend Python environment."""

import time

import httpx

with httpx.Client(
    base_url="http://127.0.0.1:8000",
    headers={"Authorization": "Bearer relay-demo-admin"},
    timeout=20,
) as client:

    def mode(value):
        client.post(
            "/api/simulate", json={"provider": "primary", "mode": value}
        ).raise_for_status()

    def check(expected):
        result = (
            client.post(
                "/v1/chat/completions",
                json={
                    "model": "demo",
                    "strategy": "priority",
                    "messages": [{"role": "user", "content": "check routing"}],
                },
            )
            .raise_for_status()
            .json()
        )
        stats = client.get("/api/stats").raise_for_status().json()
        event = next(row for row in stats["events"] if row["id"] == result["id"])
        print(
            event["provider"], [a["status"] for a in event["attempts"]], event["reason"]
        )
        assert event["provider"] == expected
        return stats

    mode("ok")
    check("primary")
    try:
        mode("outage")
        check("backup")
        check("backup")
    finally:
        mode("ok")
    time.sleep(5.2)
    history = check("primary")["incidents"]
    transitions = [h["state"] for h in history if h["provider"] == "primary"][:3]
    assert transitions == ["closed", "half-open", "open"], transitions
    print(" -> ".join(reversed(transitions)))
