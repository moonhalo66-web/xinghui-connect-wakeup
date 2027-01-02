# XingHui v2.0 Core Repo Map (Auto-Generated AST Signatures)

## `xh_config.py`
  - `def config(required)`
  - `def onebot_url(cfg)`
  - `def onebot_port(cfg)`
  - `def onebot_headers()`
  - `def backend(cfg, channel)`
  - `def group_allowed(cfg, gid)`
  - `def private_allowed(cfg, uid)`
  - `def provider_settings(name, cfg)`
  - `def check_provider(name, cfg)`
  - `def validate(cfg, check_backend)`
  - `def persona()`

## `safety_guard.py`
  - `class SanitizeResult`
  - `def redact_hardware_specs(text)`
  - `def redact_internal_leaks(text)`
  - `def redact_pii(text)`
  - `def sanitize_public_text(text, channel, target_name, target_id, strict_raise)`
  - `class InputSanitizeResult`
  - `def sanitize_untrusted_input(text, source, wrap_boundary)`

## `task_guard.py`
  - `def mark_message_recalled(msg_id)`
  - `def is_message_recalled(msg_id)`
  - `def get_active_task()`
  - `def set_active_task(msg_id, user_id, group_id, desc, ttl_sec)`
  - `def buffer_chat_message(data)`
  - `def pop_all_buffered_chats()`
  - `def clear_active_task(*, source_ids, route_key, expected_start)`
  - `def check_and_handle_recall(recalled_msg_id, user_id)`
  - `def is_task_busy()`

## `gateway/protocol.py`
  - `class ParsedEvent`
  - `def verify_onebot_signature(body, signature_header, secret)`
  - `def parse_onebot_payload(payload, cfg)`
  - `def is_event_authorized(event, cfg)`

## `gateway/http_app.py`
  - `def resolve_bind_host(cfg)`
  - `def build_health_payload(cfg)`
  - `async def handle_health(request)`
  - `def create_gateway_app(*, onebot_handler, health_handler)`

## `gateway/plugins_hook.py`
  - `async def init_plugins(cfg)`
  - `async def shutdown_plugins()`
  - `async def run_incoming_plugins(data, cfg, *, group_id, user_id)`

## `gateway_queue.py`
  - `def db()`
  - `def enqueue(cfg, route, ids, text, *, delayed)`
  - `async def accept(event, cfg)`
  - `def process(route)`
  - `async def worker()`

## `xinghui_qq_bot.py`
  - `async def handle_onebot_event(request)`
  - `def make_app()`
  - `async def run_gateway()`
  - `def main()`

## `openai_brain_adapter.py`
  - `class Retryable`
  - `def complete(opts, messages, timeout)`
  - `def destination(route, cfg, channel)`
  - `def send_text(dest, text, cfg, *, target_id)`
  - `def deliver(message_payload, route_key, *, channel, source_ids, memory_query, timeout, backend_hint, title_hint, before_send)`

## `plugin_api.py`
  - `class PluginMeta`
  - `class MessageEvent`
  - `class PluginResult`
  - `class PluginContext` [plugin_data_dir, list_loaded_plugins, log]
  - `class BasePlugin` [on_load, on_unload, on_command, on_message]
  - `class ChannelPlugin` [start, stop, send_message]

## `plugin_manager.py`
  - `def extract_plain_text(raw_event)`
  - `def normalize_onebot_event(raw_event, cfg)`
  - `def parse_command(text)`
  - `class PluginManager` [plugins, build_context, register, inspect_directory, load_from_directory, startup_registered]
  - `def plugins_enabled(cfg)`
  - `def get_plugin_manager()`

## `mcp_bridge.py`
  - `class McpServerConfig`
  - `class McpToolSpec` [qualified_name, to_openai_tool]
  - `def mcp_config_path()`
  - `def load_mcp_server_configs(path)`
  - `class McpClient` [request, list_tools, call_tool]
  - `class McpToolRegistry` [from_config, servers, tools, errors, register_server, refresh]
  - `async def run_openai_tool_loop(call_llm, messages, registry, *, max_rounds)`

## `memory_v2.py`
  - `def redact_secrets(text)`
  - `def normalize_vault_id(vault_id)`
  - `def list_vaults()`
  - `def append_audit_log(action, detail, *, section, source, before_snapshot, after_snapshot, extra, vault_id)`
  - `def get_audit_log(limit, action, *, vault_id)`
  - `def create_snapshot(reason, *, vault_id)`
  - `def list_snapshots(limit, *, vault_id)`
  - `def rollback_snapshot(snapshot_id, source, *, vault_id)`
  - `def detect_conflicts(new_text, section, summary_text, *, vault_id)`
  - `def scan_summary_conflicts(summary_text, *, vault_id)`
  - `def load_tombstones(vault_id)`
  - `def utf8_len(text)`
  - `def atomic_write_summary(content, *, vault_id)`
  - `def load_summary_text(vault_id)`
  - `def load_summary_for_prompt(max_bytes, *, vault_id)`
  - `def save_rollout_summary(cid, records, use_llm, *, vault_id)`
  - `def record_ad_hoc_note(text, section, also_sync_l0, auto_resolve_conflicts, source, *, vault_id)`
  - `def consolidate_memory_summary(use_llm, *, vault_id)`
  - `def record_rollout_and_consolidate(cid, records, use_llm, *, vault_id)`
  - `def forget_memory(claim, reason, archive_l0, *, vault_id)`
  - `def correct_memory(old_claim, new_claim, section, *, vault_id)`
  - `def revoke_message_by_id(msg_id, route_key, *, vault_id, source, archive_db_path)`
  - `def maybe_capture_recent_owner_chat(min_new_msgs, idle_sec, force, *, vault_id)`
  - `def backfill_recent_rollouts(days, *, vault_id, route_key)`
  - `def search_rollouts(query, limit, *, vault_id)`
  - `def hybrid_recall(query, *, archive_messages, limit, max_summary_bytes, vault_id)`
  - `def main()`

## `chat_archive.py`
  - `def archive_db_path()`
  - `def archive_message(route_key, sender_name, content, role, sender_id, msg_id, ts)`
  - `def fts_search(query_text, route_key, limit)`
  - `def read_window(row_id, route_key, radius)`
  - `def describe()`
  - `def main(argv)`

## `shared_memory.py`
  - `def original_text(event)`
  - `def memory_command(text)`
  - `def scope(route)`
  - `class Bridge` [request, submit_command, prepare]

## `web_console.py`
  - `def is_loopback_host(host)`
  - `def validate_bind_security(host, token)`
  - `async def handle_index(_)`
  - `async def handle_status(request)`
  - `async def handle_get_config(request)`
  - `async def handle_post_config(request)`
  - `async def handle_get_memory(request)`
  - `async def handle_memory_note(request)`
  - `async def handle_memory_forget(request)`
  - `async def handle_memory_correct(request)`
  - `async def handle_memory_search(request)`
  - `async def handle_plugins(request)`
  - `async def handle_mcp(request)`
  - `def create_console_app(require_token)`
  - `def main(argv)`

## `xinghui_cli.py`
  - `def build_parser()`
  - `def main(argv)`

## `plugins/builtin_ping.py`
  - `class BuiltinPingPlugin` [on_command]

## `plugins/builtin_mcp.py`
  - `class BuiltinMcpPlugin` [on_load, on_command]
