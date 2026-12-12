from ambient.engine.categories import categorize


def test_categorize_action_rules():
    assert categorize("reviewing a pull request") == "building"
    assert categorize("troubleshooting ambient server setup") == "building"
    assert categorize("checking their email inbox") == "comms"
    assert categorize("responding to email notifications") == "comms"
    assert categorize("reviewing deal diligence notes") == "dealflow"
    assert categorize("browsing linkedin feed") == "dealflow"
    assert categorize("1:1 sync with Alex") == "meetings"
    assert categorize("browsing sports news online") == "personal"
    assert categorize("reviewing microsoft entra settings") == "admin"


def test_categorize_app_fallback_and_default():
    assert categorize(None, "Terminal") == "building"
    assert categorize(None, "Microsoft Outlook") == "comms"
    assert categorize(None, None) == "research"


def test_categorize_sharpened_rules():
    assert categorize("searching for breakfast ideas online") == "personal"
    assert categorize("managing devices on tailscale network") == "building"
    assert categorize("configuring the ambient mcp server") == "building"
    assert categorize("researching potential investments") == "dealflow"
    assert categorize("browsing linkedin profiles") == "dealflow"
    assert categorize("setting up tracking in airtable") == "dealflow"
