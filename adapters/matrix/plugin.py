"""Register the AgentTeams-owned Matrix transport with QwenPaw."""


class AgentTeamsMatrixPlugin:
    def register(self, api):
        from .agentteams_matrix.chat_context import router
        from .agentteams_matrix.channel import AgentTeamsMatrixChannel
        from .agentteams_matrix.session_receipts import session_receipt_middleware

        api.register_http_router(router, prefix="/v1/chat")
        api.register_middleware(session_receipt_middleware, priority=20)

        api.register_channel(
            AgentTeamsMatrixChannel,
            label="AgentTeams Matrix",
            description="Managed Matrix transport for AgentTeams rooms.",
            config_fields=[
                {"name": "enabled", "label": "Enabled", "type": "switch"},
                {"name": "homeserver", "label": "Homeserver", "type": "text", "required": True},
                {"name": "user_id", "label": "User ID", "type": "text", "required": True},
                {"name": "access_token", "label": "Access Token", "type": "password", "required": True},
                {"name": "encryption", "label": "Encryption", "type": "switch"},
                {"name": "require_mention", "label": "Require mention", "type": "switch"},
                {
                    "name": "share_session_in_group",
                    "label": "Share session in group",
                    "type": "switch",
                },
                {"name": "show_thinking", "label": "Show thinking", "type": "switch"},
                {"name": "show_tool_calls", "label": "Show tool calls", "type": "switch"},
                {"name": "show_tool_results", "label": "Show tool results", "type": "switch"},
            ],
        )

        # FLAP-DEFECT-20261123: process-level self-healing supervisor.
        # An object-level supervisor dies with stop() during the boot
        # reload storm, so supervision is anchored at process level: it
        # converges the channel to its config-desired state through the
        # app's own /restart primitive and survives workspace
        # replacements/reloads until process exit.
        #
        # Primary anchor = direct start from register(): this app version
        # executes plugin startup hooks at server-ready time = BEFORE the
        # background plugin load, so a hook-only anchor is never executed
        # (silent failure). register() runs inside the running event loop
        # during plugin load = immediate task creation. The startup-hook
        # registration is kept as a fallback for app versions that run
        # startup hooks after plugin load; start_supervisor() is
        # idempotent.
        from .agentteams_matrix import self_heal

        api.register_startup_hook(
            "agentteams_matrix_self_heal",
            self_heal.start_supervisor,
            priority=300,
        )
        api.register_shutdown_hook(
            "agentteams_matrix_self_heal_stop",
            self_heal.stop_supervisor,
            priority=300,
        )
        self_heal.start_supervisor()


plugin = AgentTeamsMatrixPlugin()
