"""Cloudflare specifics for the common generated.py: secret-returning tools, withheld fields, effect notes."""
from .generated_ops import OPS

# Tools whose answer carries a secret in plain text (off by default like every generated tool).
SECRET_TOOLS = frozenset("""
cloudflare_notification_destinations_with_pager_duty_con_5a367d cloudflare_account_billing_pay_invoice
cloudflare_stream_live_inputs_create_a_live_input cloudflare_stream_live_inputs_retrieve_a_live_input
cloudflare_stream_live_inputs_update_a_live_input cloudflare_stream_live_inputs_create_a_live_input_media_alias
cloudflare_stream_live_inputs_retrieve_a_live_input_media_alias cloudflare_stream_live_inputs_update_a_live_input_media_alias
cloudflare_stream_webhook_create_webhooks cloudflare_stream_webhook_view_webhooks
cloudflare_stream_webhook_create_webhooks_media_alias cloudflare_stream_webhook_view_webhooks_media_alias
cloudflare_add_participant cloudflare_workers_ai_download_finetune_asset
cloudflare_magic_ipsec_tunnels_create_ipsec_tunnels cloudflare_create_hyperdrive_database_signature
cloudflare_get_zones_zone_identifier_zaraz_config cloudflare_put_zones_zone_identifier_zaraz_config
cloudflare_get_zones_zone_identifier_zaraz_export cloudflare_get_zones_zone_identifier_zaraz_default
cloudflare_get_zones_zone_identifier_zaraz_config_history
cloudflare_list_deploy_hooks cloudflare_get_deploy_hook cloudflare_create_deploy_hook cloudflare_update_deploy_hook
cloudflare_list_environment_variables cloudflare_upsert_environment_variables
cloudflare_worker_tail_logs_list_tails cloudflare_worker_tail_logs_start_tail cloudflare_pages_deployment_create_tail
cloudflare_artifacts_repos_create cloudflare_artifacts_repos_fork cloudflare_artifacts_repos_shallow_fork
cloudflare_artifacts_repos_import cloudflare_brapi_post_devtools_acquire cloudflare_brapi_post_script
cloudflare_cloudflare_tunnel_create_a_cloudflare_tunnel cloudflare_cws_create_basic_auth_credential
cloudflare_cws_create_basic_auth_secret cloudflare_create_override_code cloudflare_get_registration_override_codes
cloudflare_cloudflare_tunnel_create_a_warp_connector_tunnel
cloudflare_d1_export_database cloudflare_cloudflare_images_create_authenticated_direct_51f6c0
cloudflare_stream_videos_upload_videos_via_direct_upload_1d6444 cloudflare_stream_videos_upload_videos_via_direct_upload_ur_ls
cloudflare_stream_downloads_create_type_specific_downloa_55cbb1 cloudflare_stream_downloads_create_type_specific_downloads
cloudflare_stream_mp4_downloads_create_downloads cloudflare_get_session_chat cloudflare_get_session_summary
cloudflare_get_session_transcript cloudflare_radar_post_reports_dataset_download_url
cloudflare_pay_per_crawl_get_terms_signature_link cloudflare_get_interconnect_loa cloudflare_get_interconnect_loa_default_name
""".split())

# Response keys withheld from every other tool.
DROP_FIELDS = (
    "client_secret", "auth_client_secret", "tunnel_secret", "token", "api_key", "password", "secret", "private_key",
    "auth_credentials", "auth_header", "override_code", "streamKey", "passphrase", "psk", "access_client_secret",
    "secret_access_key", "verification_key", "custom_key", "env_vars", "secret_text", "plain_text",
    "webSocketDebuggerUrl", "deploy_hook_url",
)
UNTESTED = True
READ_POST_KWARGS = {"read_only": True}
DROP_PATTERN = (r"(secret|passw(or)?d|passphrase|private_?key|signing_?key|pre_?shared_?key|(access|refresh|session|api|auth)_?token"
                r"|api_?key|connection_?string|license_?key|credential|^authorization$|^dsn$|destination_conf|upload_?url|^psk$)")
PAGING_PARAMS = (("per_page", "page"), ("limit", "page"), ("limit", "offset"), ("per_page", "cursor"))

EFFECTS = {}
for _op in OPS:
    if _op["cls"] == "high_risk":
        if _op["method"] == "DELETE":
            EFFECTS[_op["name"]] = "Deletes the resource. Deletion cannot be undone through this API."
        else:
            EFFECTS[_op["name"]] = "May overwrite or remove existing data; check the vendor system before relying on the old state."
    elif _op["cls"] == "write":
        EFFECTS[_op["name"]] = "Creates or changes data in Cloudflare; the previous values are not kept."

# Effect notes where the generic text would be wrong.
for _n, _t in {
    "cloudflare_d1_undelete_database": "Restores a deleted D1 database.",
    "cloudflare_account_billing_pay_invoice": "Charges the account's payment method for the invoice; a payment cannot be undone through this API.",
}.items():
    if any(o["name"] == _n for o in OPS):
        EFFECTS[_n] = _t
