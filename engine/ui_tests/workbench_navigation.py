"""Navigate the workbench through the same grouped controls shown to users."""


def open_page(app, destination):
    from early_winter.workbench.navigation import LOCATIONS

    section, group = LOCATIONS[destination]
    current_section, _ = LOCATIONS[app.session_state["workspace"]]
    if section != current_section:
        if section == "設定":
            app.button(key="ew_settings_link").click().run()
        else:
            app.radio(key="ew_main_section").set_value(section).run()
    if section == "市場研究" and app.segmented_control(key="ew_market_group").value != group:
        app.segmented_control(key="ew_market_group").set_value(group).run()
    if app.session_state["workspace"] != destination:
        app.segmented_control(key="ew_leaf").set_value(destination).run()
    if app.session_state["workspace"] != destination:
        raise AssertionError(f"Visible navigation failed to open {destination!r}")


def set_session_key(app, value):
    previous = app.session_state["workspace"]
    open_page(app, "AI 與研究")
    app.text_input(key="ai_api_key").set_value(value).run()
    open_page(app, previous)
