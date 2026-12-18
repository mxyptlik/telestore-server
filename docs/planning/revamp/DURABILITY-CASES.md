# TeleStore durability verification

This matrix contains 200 individually executable cases, including 75 edge cases. It combines existing regression coverage with targeted receipt and concurrency cases added for this verification. The frontend test suite and live provider drill are additional checks. A test that exercises a provider mock does not establish Telegram delivery.

## Paths and effects

| Product path | Direct outcome | Follow-on invariants |
|---|---|---|
| Signup, login, Google, session and recovery | Validate identity, issue or revoke access | Existing users stay reachable. Rejected writes do not reserve storage or expose credentials. |
| API key creation, authorization and revocation | Apply the correct permission and ownership boundary | One customer cannot discover or mutate another customer's files or job status. Revoked keys lose access. |
| Upload admission, multipart and resumable chunks | Enforce length, offset, quota and available disk | Rejected input leaves positions and reservation counts intact. Concurrent requests cannot consume the same capacity twice. |
| Finalization, Redis outbox and Telegram workers | Convert accepted bytes to a durable job and send at most one confirmed attempt | Concurrent replay returns the same job. Loss of a provider acknowledgment goes to review. Completed cleanup preserves status and retry identity. |
| File listing, folders, rename, search and pagination | Return the requested account's metadata and stable cursors | Renames do not transfer bytes. Pages avoid duplicates and preserve ownership boundaries. |
| Downloads, ranges, public links and SDK resume | Return only authorized bytes from the intended representation | The client must never mix two files. Revoke and expiry checks remain effective after links have been issued. |
| Trash, recovery, replicas and encrypted database backup | Recover verified storage or refuse unsafe deletion | No unknown transfer is silently replayed. A surviving replica and migration history remain usable after recovery. |
| Owner console, feature gates, metrics and alerts | Enforce owner scope and expose recorded state | Ordinary users see no platform data. Retries and duplicate delivery do not inflate observed events. |
| Python SDK and browser recovery | Follow server status, IDs and transfer contracts | Accepted uploads remain discoverable after interruptions. Credentials do not move across origins. |

The matrix's 2 GiB case covers receipt admission metadata. Its bounded-chunk cases verify actual bytes on a smaller scale. PostgreSQL concurrency cases use two simultaneous connections and assert both the response and persisted state. The [packaged stress drill](#packaged-stress-drill) covers full-size byte transfers separately.

## Case checklist

| ID | Class | Area | Executable test | Result |
|---|---|---|---|---|
| DUR-001 | Core | authentication | `tests/authentication/test_account_regressions.py::AccountRegressionTests::test_admin_creation_hashes_entered_password` | [x] Passed |
| DUR-002 | Core | authentication | `tests/authentication/test_backup_registration.py::RoomBackupRegistrationTests::test_joining_existing_room_supplies_destination_to_worker` | [x] Passed |
| DUR-003 | Core | authentication | `tests/authentication/test_client_contracts.py::ClientSessionContractTests::test_logout_session_does_not_expose_previous_user` | [x] Passed |
| DUR-004 | Core | authentication | `tests/authentication/test_customer_journeys.py::CustomerJourneyTests::test_api_key_create_use_and_revoke` | [x] Passed |
| DUR-005 | Core | authentication | `tests/authentication/test_google_auth.py::GoogleAuthJsonViewTests::test_creates_new_user_and_assigns_dining_room` | [x] Passed |
| DUR-006 | Core | authentication | `tests/authentication/test_password_reset.py::PasswordRecoveryTests::test_limits_and_csrf_are_enforced` | [x] Passed |
| DUR-007 | Core | authentication | `tests/authentication/test_account_regressions.py::AccountRegressionTests::test_existing_email_cannot_be_registered_with_different_case` | [x] Passed |
| DUR-008 | Core | authentication | `tests/authentication/test_backup_registration.py::RoomBackupRegistrationTests::test_new_room_provisioning_registers_its_created_backup_channel` | [x] Passed |
| DUR-009 | Core | authentication | `tests/authentication/test_client_contracts.py::ClientSessionContractTests::test_superuser_is_not_implied_by_staff_status` | [x] Passed |
| DUR-010 | Core | authentication | `tests/authentication/test_customer_journeys.py::CustomerJourneyTests::test_search_metadata_share_trash_and_restore_journey` | [x] Passed |
| DUR-011 | Core | authentication | `tests/authentication/test_google_auth.py::GoogleAuthJsonViewTests::test_returns_clear_token_validation_errors` | [x] Passed |
| DUR-012 | Core | authentication | `tests/authentication/test_password_reset.py::PasswordRecoveryTests::test_normalized_mailbox_receives_one_recovery_link` | [x] Passed |
| DUR-013 | Core | authentication | `tests/authentication/test_account_regressions.py::AccountRegressionTests::test_login_resolves_normalized_email_to_legacy_username` | [x] Passed |
| DUR-014 | Core | authentication | `tests/authentication/test_client_contracts.py::AuthenticationPageCompatibilityTests::test_auth_get_uses_built_spa_and_sets_csrf_cookie` | [x] Passed |
| DUR-015 | Core | authentication | `tests/authentication/test_customer_journeys.py::CustomerJourneyTests::test_session_revocation_is_account_scoped_and_keeps_current_session` | [x] Passed |
| DUR-016 | Core | authentication | `tests/authentication/test_google_auth.py::GoogleTokenVerificationHelperTests::test_passes_clock_skew_to_google_library` | [x] Passed |
| DUR-017 | Core | authentication | `tests/authentication/test_password_reset.py::PasswordRecoveryTests::test_request_is_neutral_and_email_uses_trusted_origin` | [x] Passed |
| DUR-018 | Core | authentication | `tests/authentication/test_account_regressions.py::AccountRegressionTests::test_session_expiry_keeps_revoked_key_active_and_returns_json_error` | [x] Passed |
| DUR-019 | Core | authentication | `tests/authentication/test_client_contracts.py::AuthenticationPageCompatibilityTests::test_legacy_post_login_remains_compatible_even_with_build` | [x] Passed |
| DUR-020 | Core | authentication | `tests/authentication/test_customer_journeys.py::CustomerJourneyTests::test_settings_profile_preferences_password_and_login` | [x] Passed |
| DUR-021 | Core | files | `tests/files/test_download.py::DownloadFileTestCase::test_download_file_not_found` | [x] Passed |
| DUR-022 | Core | files | `tests/files/test_download_names.py::DownloadDisplayNameTests::test_display_names_are_encoded_by_django` | [x] Passed |
| DUR-023 | Core | files | `tests/files/test_file_api.py::UploadAndDownloadTests::test_ambiguous_direct_upload_never_resends` | [x] Passed |
| DUR-024 | Core | files | `tests/files/test_hardening.py::HardeningTests::test_api_key_is_hashed_and_authenticates` | [x] Passed |
| DUR-025 | Core | files | `tests/files/test_library.py::LibraryTests::test_bad_filters_and_json` | [x] Passed |
| DUR-026 | Core | files | `tests/files/test_receipt_recovery.py::ReceiptRecoveryTests::test_browser_chunk_above_form_memory_limit` | [x] Passed |
| DUR-027 | Core | files | `tests/files/test_review_regressions.py::ReviewRegressions::test_html_is_sandboxed_and_downloaded` | [x] Passed |
| DUR-028 | Core | files | `tests/files/test_download.py::DownloadFileTestCase::test_download_large_file_via_user_client` | [x] Passed |
| DUR-029 | Core | files | `tests/files/test_download_names.py::DownloadDisplayNameTests::test_existing_files_keep_original_download_name` | [x] Passed |
| DUR-030 | Core | files | `tests/files/test_file_api.py::UploadAndDownloadTests::test_delete_via_api_key_works_for_owner` | [x] Passed |
| DUR-031 | Core | files | `tests/files/test_hardening.py::HardeningTests::test_api_key_list_never_returns_raw_key` | [x] Passed |
| DUR-032 | Core | files | `tests/files/test_library.py::LibraryTests::test_cursor_pagination_binds_scope_and_owner` | [x] Passed |
| DUR-033 | Core | files | `tests/files/test_receipt_recovery.py::ReceiptRecoveryTests::test_other_owner_cannot_discover_receipt_or_job_headers` | [x] Passed |
| DUR-034 | Core | files | `tests/files/test_review_regressions.py::ReviewRegressions::test_https_urls_preserve_scheme` | [x] Passed |
| DUR-035 | Core | files | `tests/files/test_download.py::DownloadFileTestCase::test_download_small_file_with_streaming` | [x] Passed |
| DUR-036 | Core | files | `tests/files/test_file_api.py::UploadAndDownloadTests::test_download_returns_bytes_not_url_string` | [x] Passed |
| DUR-037 | Core | files | `tests/files/test_hardening.py::HardeningTests::test_api_upload_defaults_to_pending_for_small_file` | [x] Passed |
| DUR-038 | Core | files | `tests/files/test_library.py::LibraryTests::test_folder_page_continues` | [x] Passed |
| DUR-039 | Core | files | `tests/files/test_receipt_recovery.py::ReceiptRecoveryTests::test_receiving_headers_and_expiration` | [x] Passed |
| DUR-040 | Core | files | `tests/files/test_review_regressions.py::ReviewRegressions::test_plaintext_update_is_always_hashed` | [x] Passed |
| DUR-041 | Core | files | `tests/files/test_download.py::DownloadFileTestCase::test_download_telegram_error_handling` | [x] Passed |
| DUR-042 | Core | files | `tests/files/test_file_api.py::UploadAndDownloadTests::test_paginated_sdk_listing` | [x] Passed |
| DUR-043 | Core | files | `tests/files/test_hardening.py::HardeningTests::test_backup_endpoint_accepts_internal_token` | [x] Passed |
| DUR-044 | Core | files | `tests/files/test_library.py::LibraryTests::test_large_library_keeps_response_bounded` | [x] Passed |
| DUR-045 | Core | files | `tests/files/test_review_regressions.py::ReviewRegressions::test_provider_id_collision_does_not_mutate_other_owner` | [x] Passed |
| DUR-046 | Core | files | `tests/files/test_download.py::DownloadFileTestCase::test_large_file_view_is_also_streamed` | [x] Passed |
| DUR-047 | Core | files | `tests/files/test_file_api.py::UploadAndDownloadTests::test_upload_is_idempotent_when_file_id_repeats` | [x] Passed |
| DUR-048 | Core | files | `tests/files/test_hardening.py::HardeningTests::test_expiring_public_file_requires_signed_link_and_can_be_revoked` | [x] Passed |
| DUR-049 | Core | files | `tests/files/test_library.py::LibraryTests::test_metadata_rename_preserves_provider_and_filters` | [x] Passed |
| DUR-050 | Core | files | `tests/files/test_review_regressions.py::ReviewRegressions::test_session_management_does_not_expose_bearer` | [x] Passed |
| DUR-051 | Core | files | `tests/files/test_download.py::GetApiKeyFromRequestTestCase::test_extract_valid_api_key` | [x] Passed |
| DUR-052 | Core | files | `tests/files/test_file_api.py::UploadAndDownloadTests::test_upload_returns_400_on_chat_not_found` | [x] Passed |
| DUR-053 | Core | files | `tests/files/test_hardening.py::HardeningTests::test_explicit_direct_upload_overrides_async_for_small_file` | [x] Passed |
| DUR-054 | Core | files | `tests/files/test_library.py::LibraryTests::test_modified_cursor_ties_and_new_insert` | [x] Passed |
| DUR-055 | Core | files | `tests/files/test_review_regressions.py::ReviewRegressions::test_staff_backup_requires_csrf` | [x] Passed |
| DUR-056 | Core | core | `tests/core/test_upload_operation_models.py::UploadOperationModelTests::test_pre_send_worker_expiry_releases_capacity_and_fences_old_worker` | [x] Passed |
| DUR-057 | Core | core | `tests/core/test_access.py::AccessPolicyTests::test_existing_object_isolation_is_preserved` | [x] Passed |
| DUR-058 | Core | core | `tests/core/test_alerts.py::OperationalAlertTests::test_delivery_marks_durable_alert_as_delivered` | [x] Passed |
| DUR-059 | Core | core | `tests/core/test_database_backup.py::DatabaseBackupTests::test_native_sqlite_round_trip_recovers_metadata` | [x] Passed |
| DUR-060 | Core | core | `tests/core/test_download_stream.py::TelegramDownloadStreamTests::test_closing_stream_cancels_producer_and_disconnects` | [x] Passed |
| DUR-061 | Core | core | `tests/core/test_features.py::FeatureTests::test_disabling_login_does_not_block_logout` | [x] Passed |
| DUR-062 | Core | core | `tests/core/test_management_commands.py::MaintenanceCommandTests::test_explicit_primary_bot_update_does_not_print_token` | [x] Passed |
| DUR-063 | Core | core | `tests/core/test_recovery.py::RecoveryTests::test_ambiguous_send_is_not_repeated` | [x] Passed |
| DUR-064 | Core | core | `tests/core/test_session_ownership.py::SessionFileLockTests::test_second_owner_times_out_until_first_releases` | [x] Passed |
| DUR-065 | Core | core | `tests/core/test_staging.py::FilesystemStagingBackendTests::test_deleting_unknown_object_is_explicit` | [x] Passed |
| DUR-066 | Core | core | `tests/core/test_telegram_transfers.py::TelegramBotApiUrlTests::test_local_gateway_upload_passes_a_file_uri` | [x] Passed |
| DUR-067 | Core | core | `tests/core/test_upload_operation_models.py::UploadOperationModelTests::test_aged_upload_receives_one_bounded_scheduling_turn` | [x] Passed |
| DUR-068 | Core | core | `tests/core/test_usage.py::PersonalUsageTests::test_daily_buckets_include_full_first_calendar_day` | [x] Passed |
| DUR-069 | Core | core | `tests/core/test_access.py::AccessPolicyTests::test_feature_availability_is_separate_from_grants_and_enforced` | [x] Passed |
| DUR-070 | Core | core | `tests/core/test_download_stream.py::TelegramDownloadStreamTests::test_stream_yields_bounded_chunks_and_clips_requested_length` | [x] Passed |
| DUR-071 | Core | core | `tests/core/test_management_commands.py::MaintenanceCommandTests::test_imports_have_no_database_side_effects` | [x] Passed |
| DUR-072 | Core | core | `tests/core/test_recovery.py::RecoveryTests::test_default_policy_prevents_purge` | [x] Passed |
| DUR-073 | Core | core | `tests/core/test_session_ownership.py::UserClientOwnershipTests::test_client_holds_lock_until_disconnect` | [x] Passed |
| DUR-074 | Core | core | `tests/core/test_staging.py::FilesystemStagingBackendTests::test_filesystem_materialization_reuses_the_ready_path` | [x] Passed |
| DUR-075 | Core | core | `tests/core/test_telegram_transfers.py::TelegramBotApiUrlTests::test_local_gateway_url_uses_configured_base` | [x] Passed |
| DUR-076 | Core | core | `tests/core/test_upload_operation_models.py::UploadOperationModelTests::test_bot_health_and_scheduling_accounts_are_shared_records` | [x] Passed |
| DUR-077 | Core | core | `tests/core/test_usage.py::PersonalUsageTests::test_empty_usage_is_zero_not_sample_data` | [x] Passed |
| DUR-078 | Core | core | `tests/core/test_access.py::AccessPolicyTests::test_no_role_catalogue_even_for_owner` | [x] Passed |
| DUR-079 | Core | core | `tests/core/test_management_commands.py::MaintenanceCommandTests::test_unknown_bot_does_not_deactivate_existing_bots` | [x] Passed |
| DUR-080 | Core | core | `tests/core/test_recovery.py::RecoveryTests::test_delete_blocks_old_links_but_preserves_bytes_and_audit` | [x] Passed |
| DUR-081 | Core | core | `tests/core/test_staging.py::FilesystemStagingBackendTests::test_object_materialization_enforces_worker_scratch_limit` | [x] Passed |
| DUR-082 | Core | core | `tests/core/test_telegram_transfers.py::UploadFileViaUserClientSyncTests::test_sync_wrapper_passes_arguments_to_async_function` | [x] Passed |
| DUR-083 | Core | core | `tests/core/test_upload_operation_models.py::UploadOperationModelTests::test_bot_result_updates_shared_channel_health` | [x] Passed |
| DUR-084 | Core | core | `tests/core/test_usage.py::PersonalUsageTests::test_owner_scope_trash_exclusion_dates_and_display_name` | [x] Passed |
| DUR-085 | Core | core | `tests/core/test_access.py::AccessPolicyTests::test_registered_action_authentication_is_enforced_before_view` | [x] Passed |
| DUR-086 | Core | core | `tests/core/test_recovery.py::RecoveryTests::test_deleted_files_excluded_from_backup_and_trash_hides_locations` | [x] Passed |
| DUR-087 | Core | core | `tests/core/test_staging.py::FilesystemStagingBackendTests::test_verify_detects_changed_staged_content` | [x] Passed |
| DUR-088 | Core | core | `tests/core/test_telegram_transfers.py::UploadFileViaUserClientSyncTests::test_sync_wrapper_propagates_exceptions` | [x] Passed |
| DUR-089 | Core | core | `tests/core/test_upload_operation_models.py::UploadOperationModelTests::test_capacity_deferral_keeps_the_same_attempt_durably_queued` | [x] Passed |
| DUR-090 | Core | operations | `tests/operations/test_backups.py::OwnerBackupTests::test_csrf_required_for_post` | [x] Passed |
| DUR-091 | Core | operations | `tests/operations/test_platform_metrics.py::OperationsTests::test_activity_distinct_real_cutoff_and_poll_exclusion` | [x] Passed |
| DUR-092 | Core | operations | `tests/operations/test_streaming.py::StreamMetricsTests::test_async_complete_and_close_preserve_async_source` | [x] Passed |
| DUR-093 | Core | operations | `tests/operations/test_backups.py::OwnerBackupTests::test_explicit_post_queues_existing_task` | [x] Passed |
| DUR-094 | Core | operations | `tests/operations/test_platform_metrics.py::OperationsTests::test_all_endpoints_require_active_superuser` | [x] Passed |
| DUR-095 | Core | operations | `tests/operations/test_streaming.py::StreamMetricsTests::test_complete_counts_once_and_preserves_response` | [x] Passed |
| DUR-096 | Core | operations | `tests/operations/test_backups.py::OwnerBackupTests::test_history_is_bounded_and_sanitized` | [x] Passed |
| DUR-097 | Core | operations | `tests/operations/test_platform_metrics.py::OperationsTests::test_completion_dedup_and_inventory_deletion_are_distinct` | [x] Passed |
| DUR-098 | Core | operations | `tests/operations/test_streaming.py::StreamMetricsTests::test_middleware_classifies_public_stream_and_excludes_errors_and_head` | [x] Passed |
| DUR-099 | Core | operations | `tests/operations/test_backups.py::OwnerBackupTests::test_requires_active_owner_session` | [x] Passed |
| DUR-100 | Core | operations | `tests/operations/test_platform_metrics.py::OperationsTests::test_incidents_omit_raw_provider_details` | [x] Passed |
| DUR-101 | Core | operations | `tests/operations/test_platform_metrics.py::OperationsTests::test_legacy_sync_response_dedup_and_linked_job` | [x] Passed |
| DUR-102 | Core | operations | `tests/operations/test_platform_metrics.py::OperationsTests::test_rolled_back_success_does_not_persist_event` | [x] Passed |
| DUR-103 | Core | sdk | `sdk/python/tests/test_client.py::TestClientInit::test_empty_api_key_raises` | [x] Passed |
| DUR-104 | Core | sdk | `sdk/python/tests/test_recovery.py::test_recovery_methods_use_authenticated_owner_endpoints` | [x] Passed |
| DUR-105 | Core | sdk | `sdk/python/tests/test_review_sdk.py::test_wait_for_upload_honors_server_polling_advice` | [x] Passed |
| DUR-106 | Core | sdk | `sdk/python/tests/test_utils.py::TestGetFileSize::test_bytes` | [x] Passed |
| DUR-107 | Core | sdk | `sdk/python/tests/test_client.py::TestClientInit::test_whitespace_api_key_raises` | [x] Passed |
| DUR-108 | Core | sdk | `sdk/python/tests/test_review_sdk.py::test_image_validation_happens_before_upload` | [x] Passed |
| DUR-109 | Core | sdk | `sdk/python/tests/test_utils.py::TestGetFileSize::test_bytearray` | [x] Passed |
| DUR-110 | Core | sdk | `sdk/python/tests/test_client.py::TestClientInit::test_trailing_slash_stripped` | [x] Passed |
| DUR-111 | Core | sdk | `sdk/python/tests/test_review_sdk.py::test_file_listing_uses_continuation_cursor` | [x] Passed |
| DUR-112 | Core | sdk | `sdk/python/tests/test_utils.py::TestGetFileSize::test_path` | [x] Passed |
| DUR-113 | Core | sdk | `sdk/python/tests/test_client.py::TestClientInit::test_x_api_key_header_set` | [x] Passed |
| DUR-114 | Core | sdk | `sdk/python/tests/test_utils.py::TestGetFileSize::test_str_path` | [x] Passed |
| DUR-115 | Core | sdk | `sdk/python/tests/test_client.py::TestUpload::test_upload_from_path` | [x] Passed |
| DUR-116 | Core | sdk | `sdk/python/tests/test_utils.py::TestGetFileSize::test_filelike_does_not_consume` | [x] Passed |
| DUR-117 | Core | sdk | `sdk/python/tests/test_client.py::TestUpload::test_upload_from_bytes` | [x] Passed |
| DUR-118 | Core | sdk | `sdk/python/tests/test_utils.py::TestGetFileSize::test_filelike_at_start` | [x] Passed |
| DUR-119 | Core | sdk | `sdk/python/tests/test_client.py::TestUpload::test_upload_from_filelike` | [x] Passed |
| DUR-120 | Core | sdk | `sdk/python/tests/test_utils.py::TestGetFileSize::test_non_seekable_stream_raises_type_error` | [x] Passed |
| DUR-121 | Core | sdk | `sdk/python/tests/test_client.py::TestUpload::test_upload_file_size_error` | [x] Passed |
| DUR-122 | Core | sdk | `sdk/python/tests/test_utils.py::TestNormalizeSource::test_bytes_gives_upload_filename` | [x] Passed |
| DUR-123 | Core | sdk | `sdk/python/tests/test_client.py::TestUpload::test_upload_auth_error_on_401` | [x] Passed |
| DUR-124 | Core | sdk | `sdk/python/tests/test_utils.py::TestNormalizeSource::test_bytearray` | [x] Passed |
| DUR-125 | Core | sdk | `sdk/python/tests/test_client.py::TestUpload::test_upload_server_error_on_500` | [x] Passed |
| DUR-126 | Edge | authentication | `tests/authentication/test_backup_registration.py::RoomBackupRegistrationTests::test_signup_retry_reuses_primary_after_backup_failure` | [x] Passed |
| DUR-127 | Edge | authentication | `tests/authentication/test_account_regressions.py::AccountRegressionTests::test_database_rejects_duplicate_normalized_email` | [x] Passed |
| DUR-128 | Edge | authentication | `tests/authentication/test_backup_registration.py::RoomBackupRegistrationTests::test_assignment_preserves_disabled_and_additional_destinations` | [x] Passed |
| DUR-129 | Edge | authentication | `tests/authentication/test_client_contracts.py::ClientSessionContractTests::test_preferences_roundtrip_and_partial_updates` | [x] Passed |
| DUR-130 | Edge | authentication | `tests/authentication/test_customer_journeys.py::CustomerJourneyTests::test_signup_rejects_malformed_email_without_creating_account` | [x] Passed |
| DUR-131 | Edge | authentication | `tests/authentication/test_google_auth.py::GoogleAuthJsonViewTests::test_rejects_automatic_email_linking` | [x] Passed |
| DUR-132 | Edge | authentication | `tests/authentication/test_password_reset.py::PasswordRecoveryTests::test_delivery_failure_does_not_disclose_account_and_json_is_supported` | [x] Passed |
| DUR-133 | Edge | authentication | `tests/authentication/test_account_regressions.py::AccountRegressionTests::test_expired_session_redirects_to_the_root_login_route` | [x] Passed |
| DUR-134 | Edge | authentication | `tests/authentication/test_backup_registration.py::RoomBackupRegistrationTests::test_backfill_repairs_only_missing_registrations_and_is_repeatable` | [x] Passed |
| DUR-135 | Edge | authentication | `tests/authentication/test_client_contracts.py::AuthenticationPageCompatibilityTests::test_missing_build_reports_setup_instead_of_another_frontend` | [x] Passed |
| DUR-136 | Edge | authentication | `tests/authentication/test_google_auth.py::GoogleAuthJsonViewTests::test_rejects_missing_credential` | [x] Passed |
| DUR-137 | Edge | files | `tests/files/test_durability_races.py::ReceiptBoundaryTests::test_exact_two_gib_receipt_is_admitted_but_one_byte_over_is_rejected` | [x] Passed |
| DUR-138 | Edge | files | `tests/files/test_durability_races.py::ReceiptBoundaryTests::test_finalization_ack_survives_unlink_failure_and_cleaner_keeps_job` | [x] Passed |
| DUR-139 | Edge | files | `tests/files/test_durability_races.py::ReceiptBoundaryTests::test_oversized_chunk_preserves_offset_then_exact_limit_succeeds` | [x] Passed |
| DUR-140 | Edge | files | `tests/files/test_durability_races.py::ReceiptRaceTests::test_overlapping_writes_commit_one_chunk_and_conflict_reports_new_offset` | [x] Passed |
| DUR-141 | Edge | files | `tests/files/test_durability_races.py::ReceiptRaceTests::test_parallel_completion_acknowledges_one_job_and_keeps_its_receipt` | [x] Passed |
| DUR-142 | Edge | files | `tests/files/test_durability_races.py::ReceiptRaceTests::test_simultaneous_receipts_cannot_both_reserve_the_same_account_capacity` | [x] Passed |
| DUR-143 | Edge | files | `tests/files/test_file_api.py::UploadAndDownloadTests::test_idempotency_key_stages_once_and_rejects_different_content` | [x] Passed |
| DUR-144 | Edge | files | `tests/files/test_receipt_recovery.py::ReceiptRecoveryTests::test_late_resume_and_failed_unlink_leave_cleanup_retryable` | [x] Passed |
| DUR-145 | Edge | files | `tests/files/test_download.py::DownloadFileTestCase::test_bot_download_forwards_single_byte_range` | [x] Passed |
| DUR-146 | Edge | files | `tests/files/test_download_ranges.py::ParseByteRangeTests::test_end_is_clamped_to_file_size` | [x] Passed |
| DUR-147 | Edge | files | `tests/files/test_file_api.py::UploadAndDownloadTests::test_delete_via_api_key_forbidden_for_other_user` | [x] Passed |
| DUR-148 | Edge | files | `tests/files/test_hardening.py::HardeningTests::test_backup_endpoint_rejects_anonymous_request` | [x] Passed |
| DUR-149 | Edge | files | `tests/files/test_library.py::LibraryTests::test_folders_duplicate_cycles_and_empty_delete` | [x] Passed |
| DUR-150 | Edge | files | `tests/files/test_receipt_recovery.py::ReceiptRecoveryTests::test_completed_receipt_recovers_existing_job_without_redispatch` | [x] Passed |
| DUR-151 | Edge | files | `tests/files/test_review_regressions.py::ReviewRegressions::test_duplicate_worker_does_not_upload` | [x] Passed |
| DUR-152 | Edge | files | `tests/files/test_download.py::DownloadFileTestCase::test_download_request_has_timeout` | [x] Passed |
| DUR-153 | Edge | files | `tests/files/test_download_ranges.py::ParseByteRangeTests::test_multiple_ranges_are_rejected` | [x] Passed |
| DUR-154 | Edge | files | `tests/files/test_file_api.py::UploadAndDownloadTests::test_list_returns_only_user_files_and_masks_key` | [x] Passed |
| DUR-155 | Edge | files | `tests/files/test_hardening.py::HardeningTests::test_cleanup_expired_resumable_upload_removes_partial_bytes` | [x] Passed |
| DUR-156 | Edge | files | `tests/files/test_library.py::LibraryTests::test_shared_only_live_links_and_no_deleted_files` | [x] Passed |
| DUR-157 | Edge | files | `tests/files/test_receipt_recovery.py::ReceiptRecoveryTests::test_low_disk_rejects_chunk_without_advancing_offset` | [x] Passed |
| DUR-158 | Edge | files | `tests/files/test_review_regressions.py::ReviewRegressions::test_failed_job_retry_retains_bytes` | [x] Passed |
| DUR-159 | Edge | files | `tests/files/test_download.py::DownloadFileTestCase::test_download_with_api_key_permission_denied` | [x] Passed |
| DUR-160 | Edge | files | `tests/files/test_download_ranges.py::ParseByteRangeTests::test_open_ended_range` | [x] Passed |
| DUR-161 | Edge | files | `tests/files/test_file_api.py::UploadedFilesPageTests::test_uploaded_files_page_file_without_api_key` | [x] Passed |
| DUR-162 | Edge | core | `tests/core/test_upload_operation_models.py::UploadOperationModelTests::test_attempt_lease_renewal_extends_active_transfer_ownership` | [x] Passed |
| DUR-163 | Edge | core | `tests/core/test_access.py::AccessPolicyTests::test_api_key_discovery_does_not_inherit_cookie_only_privileges` | [x] Passed |
| DUR-164 | Edge | core | `tests/core/test_alerts.py::OperationalAlertTests::test_beat_delivers_only_new_occurrences` | [x] Passed |
| DUR-165 | Edge | core | `tests/core/test_database_backup.py::DatabaseBackupTests::test_tampering_never_publishes_plaintext` | [x] Passed |
| DUR-166 | Edge | core | `tests/core/test_download_stream.py::TelegramDownloadStreamTests::test_missing_media_fails_before_response_stream_starts` | [x] Passed |
| DUR-167 | Edge | core | `tests/core/test_email_preflight.py::EmailPreflightTests::test_reports_account_ids_on_pre_migration_schema_without_changing_accounts` | [x] Passed |
| DUR-168 | Edge | core | `tests/core/test_features.py::FeatureTests::test_disabled_flags_cover_browser_receipts_and_library` | [x] Passed |
| DUR-169 | Edge | core | `tests/core/test_management_commands.py::MaintenanceCommandTests::test_show_channels_is_read_only` | [x] Passed |
| DUR-170 | Edge | core | `tests/core/test_recovery.py::RecoveryTests::test_admin_only_after_expiry` | [x] Passed |
| DUR-171 | Edge | core | `tests/core/test_session_ownership.py::UserClientOwnershipTests::test_owner_permits_configured_parallel_transfers_on_one_client` | [x] Passed |
| DUR-172 | Edge | core | `tests/core/test_staging.py::FilesystemStagingBackendTests::test_rejects_invalid_keys_and_invalid_chunks` | [x] Passed |
| DUR-173 | Edge | core | `tests/core/test_telegram_transfers.py::TelegramRoomProvisionTests::test_reuses_provider_channel_after_lost_creation_response` | [x] Passed |
| DUR-174 | Edge | core | `tests/core/test_upload_operation_models.py::UploadOperationModelTests::test_bot_selection_skips_cooled_down_or_denied_bots_and_claims_capacity` | [x] Passed |
| DUR-175 | Edge | core | `tests/core/test_access.py::AccessPolicyTests::test_current_user_session_and_alias_are_private_and_read_only` | [x] Passed |
| DUR-176 | Edge | core | `tests/core/test_alerts.py::OperationalAlertTests::test_duplicate_signal_is_deduplicated_and_counted` | [x] Passed |
| DUR-177 | Edge | core | `tests/core/test_database_backup.py::DatabaseBackupTests::test_wrong_key_and_existing_output_are_rejected` | [x] Passed |
| DUR-178 | Edge | core | `tests/core/test_download_stream.py::TelegramDownloadStreamTests::test_startup_timeout_cancels_blocked_provider` | [x] Passed |
| DUR-179 | Edge | core | `tests/core/test_features.py::FeatureTests::test_disabled_sharing_preserves_owner_access` | [x] Passed |
| DUR-180 | Edge | core | `tests/core/test_management_commands.py::MaintenanceCommandTests::test_update_channel_targets_selected_room_only` | [x] Passed |
| DUR-181 | Edge | operations | `tests/operations/test_backups.py::OwnerBackupTests::test_active_run_blocks_duplicate` | [x] Passed |
| DUR-182 | Edge | operations | `tests/operations/test_platform_metrics.py::OperationsTests::test_failed_request_and_health_do_not_count_activity` | [x] Passed |
| DUR-183 | Edge | operations | `tests/operations/test_streaming.py::StreamMetricsTests::test_async_partial_close_records_abort` | [x] Passed |
| DUR-184 | Edge | operations | `tests/operations/test_backups.py::OwnerBackupTests::test_disabled_still_lists_history_without_queueing` | [x] Passed |
| DUR-185 | Edge | operations | `tests/operations/test_platform_metrics.py::OperationsTests::test_owner_endpoints_reject_commands` | [x] Passed |
| DUR-186 | Edge | operations | `tests/operations/test_streaming.py::StreamMetricsTests::test_partial_close_records_only_emitted_bytes_and_aborted` | [x] Passed |
| DUR-187 | Edge | operations | `tests/operations/test_backups.py::OwnerBackupTests::test_uncertain_delivery_stays_pending_and_blocks_retry` | [x] Passed |
| DUR-188 | Edge | operations | `tests/operations/test_platform_metrics.py::OperationsTests::test_partial_coverage_and_empty_history` | [x] Passed |
| DUR-189 | Edge | operations | `tests/operations/test_streaming.py::StreamMetricsTests::test_range_is_separate_and_missing_length_can_complete` | [x] Passed |
| DUR-190 | Edge | operations | `tests/operations/test_backups.py::OwnerBackupTests::test_unsupported_method_is_rejected` | [x] Passed |
| DUR-191 | Edge | sdk | `sdk/python/tests/test_review_sdk.py::test_corrupt_complete_partial_cannot_replace_destination` | [x] Passed |
| DUR-192 | Edge | sdk | `sdk/python/tests/test_client.py::TestUpload::test_upload_async_returns_pending_without_polling` | [x] Passed |
| DUR-193 | Edge | sdk | `sdk/python/tests/test_features.py::test_disabled_upload_is_distinguishable_from_authentication_failure` | [x] Passed |
| DUR-194 | Edge | sdk | `sdk/python/tests/test_review_sdk.py::test_upload_transport_failure_exposes_key_for_safe_replay` | [x] Passed |
| DUR-195 | Edge | sdk | `sdk/python/tests/test_utils.py::TestGetFileSize::test_stream_that_claims_to_be_seekable_but_fails` | [x] Passed |
| DUR-196 | Edge | sdk | `sdk/python/tests/test_client.py::TestUpload::test_upload_timeout_raises` | [x] Passed |
| DUR-197 | Edge | sdk | `sdk/python/tests/test_review_sdk.py::test_retry_uses_job_endpoint_without_uploading_bytes` | [x] Passed |
| DUR-198 | Edge | sdk | `sdk/python/tests/test_utils.py::TestNormalizeSource::test_missing_path_raises_value_error` | [x] Passed |
| DUR-199 | Edge | sdk | `sdk/python/tests/test_client.py::TestDownload::test_download_error_on_failure` | [x] Passed |
| DUR-200 | Edge | sdk | `sdk/python/tests/test_review_sdk.py::test_wait_timeout_preserves_task_id` | [x] Passed |


## Results and fixes

- All 200 planned cases passed on disposable PostgreSQL 16, including all 75 edge cases. The suite recorded four additional passing subtests inside the planned cases.
- The complete PostgreSQL suite passed 393 tests after the provider-limit changes.
- The supplemental SQLite run passed 390 tests. Three PostgreSQL-specific concurrency tests were skipped on SQLite and passed in the PostgreSQL matrix.
- All 81 frontend tests and 69 standalone SDK tests passed. TypeScript, lint, the production frontend build, and Django migration drift passed.
- Two completion requests can pass the same receipt to finalization. A late request now returns the already accepted job if the first request removed the staging file. Once a job is accepted, a failed unlink keeps the receipt eligible for cleanup and leaves the acceptance response intact.
- Two requests at the same chunk offset produced one committed chunk and one conflict with the authoritative offset. Concurrent reservation against a five-byte account limit admitted one four-byte receipt and rejected the other.
- The exact 2 GiB receipt was accepted and the 2 GiB plus one byte request was rejected. This check used metadata with an empty receipt file. Separate tests wrote and verified actual 8 MiB browser chunks.
- The private local environment gained explicit application defaults without changing existing assignments. The example documents the database choice, additional email options and optional bot display overrides.
- Bot registration now emits a safe error on provider failures or malformed responses. It keeps credential-bearing request errors and untrusted provider response bodies out of command output.
- Password and Google account creation now disclose that uploaded files are stored in Telegram channels. The self-hosting guide explains the operator's storage and retention disclosures. The unused URL-to-Telegram upload helper was removed after checking that the server and SDK had no callers.
- New uploads now default to a 2,000 MiB limit across both multipart routes and resumable receipt creation. The standard Telegram configuration gives 4,000 parts at up to 512 KiB each. The browser checks the deployment limit before reading the file. Deployments can opt into the 2 GiB application ceiling after verifying the configured transport. [Telegram upload parts](https://core.telegram.org/api/files) · [Telegram client configuration](https://core.telegram.org/api/config)
- The concurrent multipart rehearsal exposed that disk reserve checks covered browser receipt chunks but were absent from other local copies. The configured reserve is now checked while the Django multipart parser, filesystem staging, direct uploads, S3 disk spool and worker scratch write their data. Admission returns HTTP 507 on temporary disk exhaustion. Browser completion preserves the original receipt for retry, and worker scratch exhaustion retains authoritative staging and releases its pre-send leases for retry. An API replay can recover a concurrently accepted job after a staging capacity failure. The direct upload path also removes partial temporary files when the source fails. The disk-backed multipart parser counts actual received bytes before spooling, including additional file fields. Accepted API requests can still be replayed with their original bytes after an operator reduces the size limit. See `tests/core/test_staging.py`, `tests/core/test_upload_operation_models.py`, `tests/files/test_hardening.py` and `tests/files/test_durability_races.py` for the added regressions.
- The complete local SQLite-based server and included SDK suite passed 469 tests with eight skips and 42 passing subtests after these changes. PostgreSQL-specific cases are covered by the repository's PostgreSQL CI job.
- A follow-on browser recovery check found that a fully received receipt could remain in `finalizing` after an interrupted completion. A known admission rejection now returns the unaccepted receipt to the receiving state. If a job was committed before the caller's receipt was linked, HEAD or repeat completion recovers that exact job by its receipt idempotency key, even after the receipt bytes expire. The browser can explicitly retry a full finalizing receipt without creating another receipt or retransmitting bytes. A low-disk response reports the temporary capacity failure and preserves the existing receipt. The regression cases exercise the interrupted server linkage, recovery cleanup and both browser retry outcomes.
- The initial-launch command now rejects a process-local cache, probes the configured Redis cache using a short-lived atomic counter, and reports connection failures without exposing the connection URL. It also writes, verifies and deletes a small synthetic object in the configured staging backend. Shared cache and trusted proxy settings are explicit in the environment example. This protects password-reset rate limits across web workers once the intended host configures Redis and its trusted proxy addresses and verifies that the configured staging volume or bucket is usable before onboarding.
- The follow-on local suite passed 480 tests with eight environment-dependent skips and 42 passing subtests. All 83 frontend tests, TypeScript checking, lint and the production frontend build passed. The preceding disk-capacity revision also passed all four [GitHub Actions jobs](https://github.com/mxyptlik/telestore-server/actions/runs/50356177243), including SQLite and PostgreSQL 16.
- Public revision `fc27eed0bd81d9250e7316bbdff36696c3d8b115` passed all four [GitHub Actions jobs](https://github.com/mxyptlik/telestore-server/actions/runs/50358912172). The Linux SQLite suite passed 481 tests with seven skips. PostgreSQL 16 passed 487 tests with one skip. Both reported 42 passing subtests and a third-party AnyIO pytest deprecation warning. Django migration drift and dependency-context checks passed.
- To support the Railway request deadline, SDK 0.2.2 adds separate resumable upload methods and API-key receipt routes. Receipt identity binds the creating key, request UUID, filename, size and SHA-256. The server verifies exact staged bytes before acceptance and serializes competing resumable and multipart requests with a shared key. The tests cover cross-key isolation, revocation, expired receipts, checksum mismatch and reset, disk pressure, interrupted completion, concurrent creation, chunk offset races, and conflicting or matching cross-transport replay. The local PostgreSQL 16 suite passed 529 tests with two environment-dependent skips and 61 passing subtests after a concurrent cleanup regression was corrected. The standalone SDK passed 100 tests; the frontend passed 84 tests, type checking, lint and its production build. Migration drift passed.

Set `TELESTORE_TEST_POSTGRES_URL` to a disposable PostgreSQL instance. From the application root, run the IDs in this table with PowerShell 7:

```powershell
$cases = Get-Content docs/planning/revamp/DURABILITY-CASES.md |
    Where-Object { $_ -match '^\| DUR-\d{3} \|' } |
    ForEach-Object { [regex]::Match($_, '`([^`]+)`').Groups[1].Value }
python -m pytest -q @cases
```

## Live Telegram staging

The packaged web app, PostgreSQL 16, Redis, both Celery workers and Beat ran against isolated storage and a synthetic account. The migrated PostgreSQL database started with zero users. The drill verified the scoped API key, replayed uploads with identical idempotency keys and compared the returned bytes.

- At the drill's 1 MiB threshold, a 1,048,576-byte upload used the Bot API. It downloaded byte-for-byte and returned the correct six bytes for a range request. The 1,048,577-byte upload used Telethon. It stayed queued while its dedicated worker was unavailable and completed after that worker came online.
- The live backup wrote a verified Telegram replica. Soft deletion hid the original from download and restoration returned the expected bytes. After physically deleting the synthetic primary, restoration created a replacement from the replica and the SDK download matched SHA-256.
- The browser HTTP protocol accepted two 8 MiB chunks and a nine-byte tail through the packaged server. HEAD returned each authoritative offset, replaying completion returned the same job, and the 16,777,225-byte Telegram download matched. Four early stream closes left Gunicorn at its original thread counts and staging at zero bytes. This was a short cleanup check. Peak memory and sustained concurrent cancellations remain unmeasured.
- After expiring the synthetic recovery windows in staging, permanent deletion removed all three Telegram primaries and the tracked backup replica. Telegram returned no message for each tracked copy.
- Django's deployment check passed in the packaged container with HTTPS, secure cookies, closed registration and direct uploads disabled. This check used production-like settings on staging.

The [hosted-release gates](TODO.md#december-16-release-gates) track infrastructure and validation specific to a deployment.

## Packaged stress drill

The packaged stack ran on an isolated Docker network with PostgreSQL 16, Redis, Beat, Celery, four Gunicorn workers and a local Bot API simulator. The simulator read a shared staging file using the Local Bot API file-URI contract. The cluster used synthetic credentials and could not reach Telegram.

A separate read-only check against live Telegram confirmed that the staging account is standard and has a limit of 4,000 parts. The installed Telegram client uses 512 KiB parts at the configured limit, so a 2,000 MiB file requires exactly 4,000 parts. [Telegram upload configuration](https://core.telegram.org/api/config)

- Submitted 256 real 8 MiB chunks, finalized the exact 2 GiB file, downloaded all 2,147,483,648 bytes and matched SHA-256. An additional byte was rejected at admission. The simulator drill exercised the application ceiling. A full-size transfer through Telegram and the production reverse proxy remains unverified.
- A separate rehearsal rebuilt server revision `72b8d08feab6400642dc53dddc747eb57d46758e` and installed the public SDK 0.2.1 wheel. Through nginx over trusted HTTPS, the SDK submitted exactly 2,147,483,648 bytes in a multipart request accepted in 111.4 seconds. Looking up the request key returned the same task. The SDK streamed the download to disk in 100.3 seconds and matched SHA-256. The SDK rejected a one-byte-larger file locally. The database held one upload job and the simulator recorded one send. This isolated stack opted into the 2 GiB application ceiling and used a simulated provider.
- A concurrent rehearsal rebuilt `7dc5cf9ecde63f02588238cf81d6a1fcbe299787` and used the same public SDK wheel. Two synthetic users uploaded distinct 2,147,483,648-byte files through nginx over trusted HTTPS. Two synthetic bots carried the jobs on the same channel. In the first run, the requests were accepted in 382.3 and 383.8 seconds, and each request key returned its own job. Both staged hashes matched at the simulator before either provider acknowledgment was released. Temporary upload files and staging each used about 4 GiB. A cross-owner key lookup returned HTTP 404. The first run's download phase stopped because the harness expected `UploadError` for the 404, which the SDK reports as `FileNotFoundError`.
- The corrected concurrent rehearsal hit the SDK's 300-second HTTP read timeout awaiting an upload response. The SDK raised `UploadError` with advice to reuse the original request key. The end-to-end concurrent download check remained open after this attempt.
- A subsequent rehearsal of the same packaged revision and SDK wheel completed with a 650-second SDK HTTP timeout. Both 2 GiB uploads were submitted concurrently and accepted in 340.8 and 340.9 seconds. Each user recovered the same task by looking up its own request key, and cross-owner lookups returned 404. Both simulated sends reached the provider before their acknowledgments were released. The two simultaneous downloads completed in 494.7 and 496.8 seconds, each with all 2,147,483,648 bytes and its original SHA-256. The database contained exactly two completed jobs and two stored files with distinct IDs, and the simulator recorded exactly two sends. The rehearsal exited successfully. These measurements apply to the isolated local stack with an opt-in 2 GiB ceiling and simulated Telegram; throughput and delivery at the production host still need measurement.
- The final public runtime revision `fc27eed0bd81d9250e7316bbdff36696c3d8b115` repeated this rehearsal with the new disk-backed multipart limits, recovery fixes and extended preflight enabled. The distinct 2 GiB uploads were accepted simultaneously in 152.5 and 152.6 seconds. Both provider sends overlapped while acknowledgments were held, and the concurrent downloads completed in 128.7 and 129.4 seconds with exact hashes and sizes. The test finished with two jobs, two distinct stored files, two simulated sends and exit code zero. This verifies the packaged application ceiling under concurrent client activity; live Telegram and the selected hosted deployment remain separate gates.
- The API-resumable release candidate, built from public source `27627303a05b18b73ca41b428b55aa480914fd8e` plus the reviewed server and SDK changes, repeated the ceiling rehearsal with the exact SDK 0.2.2 wheel (`63240cf10508c20800e2034935a9d896d626f56a8ab65b596cabf1db24eedf4d`) and the Railway-style single-host entrypoint. Both clients deliberately lost their first successful chunk response and were then disconnected before the receipt lookup. Fresh client instances reused their original request UUIDs and recovered the 8 MiB offsets. Each used exactly 256 acknowledged chunks; the slowest chunk requests took 16.74 and 17.03 seconds. Both completion responses were also deliberately lost, and the existing durable jobs were recovered. Completion requests took 167.83 and 156.21 seconds, with total upload times of 454.5 and 454.6 seconds. Both simulated provider sends overlapped before acknowledgment. Concurrent downloads completed in 213.1 and 213.5 seconds with exact SHA-256 hashes and 2,147,483,648 bytes each. Cross-owner request lookups were denied, the application recorded exactly two completed receipts, jobs, files and provider sends, and receipt bytes were cleaned. The SDK rejected an extra byte before submitting a new receipt. The process exited zero and the single-host supervisor shut down gracefully. This demonstrates multi-request recovery under the Railway body-deadline constraint in an isolated stack; production and real maximum-size Telegram delivery still need hosted verification.
- Closed 64 downloads after 4 KiB, with up to four requests active at once. Telemetry recorded one completed full download, 64 aborts and zero failures. Gunicorn had five threads before, during and after the drill. The receipt and staging directories drained to zero bytes. Aggregate Gunicorn RSS from the cold run was approximately 350 MiB before, 467 MiB at peak and 430 MiB after. Three further batches of 64 cancellations left the thread count at five. Warmed proportional set size moved from 377,959 KiB to 379,426 KiB in this short run.
- Stopped the Celery worker with SIGKILL after the simulator persisted a synthetic file and before it returned a receipt. Lease expiry fenced the worker and released capacity. The staged object remained on disk, the job entered staff review with retry disabled, and idempotent replay returned the original job. The simulator saw one send for the interrupted file. The replacement worker completed a separate upload.
- The Procfile now uses the same 600-second Gunicorn timeout as the Docker entry point. Large completions copy and hash bytes before responding. The target proxy timeout and Gunicorn concurrency need validation at deployment.
- The browser and server use the same effective upload limit, taking active byte budgets, retained staging capacity and S3 scratch capacity into account. Durable admission enforces the global pending-job and retained-byte budgets in one database transaction. A reduction in capacity preserves replay of an already accepted SDK upload. If a browser receipt loses bytes before finalization, the next completion returns the real offset and the client can resume. The server discards staged bytes whose length disagrees with the accepted source.

## HTTPS and initial-launch rehearsal

The candidate image ran the published Procfile commands against fresh PostgreSQL 16, Redis and an isolated Bot API simulator. The [nginx example](../../../deploy/nginx.conf.example) terminated TLS with a disposable certificate that the smoke client trusted. The cluster used an internal Docker network and synthetic credentials.

- The email preflight accepted an empty schema before migrations. Django deployment checks and the read-only `check_empty_launch` command passed after migrations. Both password registration routes and the Google authentication route returned 403 over HTTPS. The database still had zero users after the probes.
- HTTP redirected to HTTPS. The page returned its configured HSTS header, emitted a secure CSRF cookie and loaded the production JavaScript bundle. A synthetic staging login then issued a secure session cookie.
- nginx rejected a 16 MiB plus one byte chunk with HTTP 413 and the stored receipt offset stayed at zero. Two 8 MiB chunks and a nine-byte tail completed one durable job. Completion replay returned the same job ID, the 16,777,225-byte download matched SHA-256, and a six-byte range returned the expected bytes.
- PostgreSQL recorded fresh Beat heartbeats from both Procfile worker queues, `celery` and `telegram-session`.
- A separate probe drill stopped and restarted disposable PostgreSQL. Through Django's HTTP and HTTPS request paths, `/healthz/` returned 200 throughout. `/readyz/` returned 503 before migrations, 200 with a migrated zero-user database, 503 during the outage, and 200 after restart. Normal HTTP routes still redirected to HTTPS.
- The final PostgreSQL regression run passed 397 tests and eight subtests. The SQLite-only check skipped on PostgreSQL and passed in the targeted SQLite run.

## Live acknowledgment recovery

On isolated PostgreSQL with an authorized staging Telegram session, a normal Bot API send stored one synthetic file in a private test channel. The drill discarded the reply before database completion. The worker marked the outcome uncertain and created no file row. Reconciliation found the Telegram document, completed the existing job through the user session, and the downloaded bytes matched SHA-256. The synthetic document was removed and the provider confirmed its absence.

Regression coverage checks that a late reply from a fenced worker cannot publish a second file, that overlapping receipt lookups settle once, and that ambiguous or mismatched receipts leave the job on hold. Older Bot API records with the same channel and message retain their existing public file ID. Staff can run `reconcile_upload_receipt` after the review window to look for conclusive delivery evidence. Automatic lookup batches stop when the Telegram session is unavailable. Workers use an authorized session and release any partial connection before giving up its lock.

## S3-compatible staging rehearsal

A disposable PostgreSQL and MinIO drill accepted 6,291,463 generated bytes and verified the SHA-256 recorded in S3 metadata. With MinIO stopped, the worker recorded a temporary staging failure before send intent and retained the source. After restart, the next attempt matched the source bytes, registered one simulated provider receipt and removed the staged object. The simulator supplied the Telegram acknowledgment. The object-store calls used the actual S3 protocol.

Regression tests distinguish a temporary S3 outage from a missing or denied object, bound automatic pre-send retries and prevent transfer, retry or cleanup against a different staging domain.

## Live Telegram size limit

The first rehearsal submitted a generated 2,097,152,000-byte file through the application's owned Telegram session. The connection dropped before Telegram acknowledged a document. Telegram confirmed deletion of the disposable private channel. The failure exposed an unfinished background task during shutdown. TeleStore now closes the Telegram client even when its socket is down and waits for asynchronous cleanup before releasing the session lock. Regression tests cover both a failed transport and cancellation during disconnect.

The second attempt reached the 32 MiB progress milestone and then ran out of its 20-minute test window. Telegram confirmed deletion of the disposable channel, and the process exited without the background-task warning. Neither attempt produced a final document receipt or a download hash. Live maximum-size delivery remains an open release gate. Telegram saves temporary upload parts separately from publishing a document. [Telegram file API](https://core.telegram.org/api/files)

The worker now prepares temporary Telegram parts while holding its renewable transfer lease. It records the intent to post only after all parts are ready. A connection loss during preparation retains the staged upload and uses the configured retry window. A lost response after the post starts enters receipt reconciliation. Regression cases verify that an expired worker cannot publish previously prepared parts and that a lost reply never schedules an automatic repost.

A separate live check of the revised transport attempted 22,020,113 generated bytes. Preparation exceeded the five-minute test window and never reached the publication callback. Telegram confirmed deletion of the disposable channel. These runs establish neither sustained throughput nor the maximum deliverable size from the intended deployment. Repeat the full upload and hash-checked download on that deployment before onboarding.

The large-file worker now keeps a bounded number of temporary 512 KiB part writes pending on its owned Telegram session. The default is four writes per upload and 120 seconds per write. Tests check exact part indices and contents, including the 4,000-part boundary and a short final part. Rejection, cancellation and timeout must drain outstanding writes without attempting a channel post. Small files continue to use Telethon's checksum uploader. [Telegram file API](https://core.telegram.org/api/files)

A live run with four part requests in flight reached the 16 MiB acknowledgment milestone of its 22,020,113-byte payload before the five-minute deadline ended the run. It did not post a document. Telegram confirmed deletion of the disposable channel.

A separate run with the final uploader used 10,485,777 generated bytes, just above the large-file protocol boundary. All 21 parts were acknowledged before the publication callback. Telegram confirmed the post after 171.7 seconds. The application stream returned the same 10,485,777 bytes and matching SHA-256 after a further 165.4 seconds. Telegram confirmed deletion of the disposable channel. The full 200-case PostgreSQL ledger also passed again, with four subtests.

The preparation worker retries a timed-out or rejected part once with the same Telegram file ID, sequence number and bytes. The download reader separately enforces an idle deadline and detects an early end of stream. Regression coverage checks cancellation while waiting, provider stalls after the first chunk, truncated responses and disconnect errors after a complete transfer.

A concurrent live rehearsal prepared two synthetic files of 10,485,777 and 10,485,791 bytes on one owned Telegram session. The test discarded a real successful response for one temporary part. Telegram accepted the identical rewrite while both files were still in progress. The two uploads posted in 282.2 seconds and the private channel held exactly two documents. Both application downloads matched their source SHA-256 hashes. Telegram confirmed deletion of the disposable channel.

A separate live test against the revised download reader verified all 262,161 generated bytes by SHA-256, then compared the last 1,027 bytes returned by an unaligned range with the original bytes. Telegram confirmed deletion of that disposable channel as well.

The stream regression suite also forces cancellation to be queued immediately before producer cleanup. A cancellation queued before the producer starts disconnecting now leaves the disconnect to finish on the producer loop.

## First-deployment preflight

On disposable PostgreSQL, the launch command verified applied migrations, zero user accounts, closed registration and secure cookie settings. With the Django probes served through a local TLS listener, `check_empty_launch --origin` rejected an untrusted certificate, passed with the test certificate trusted, and rejected HTTP 503 from public readiness while the database itself remained reachable and empty. The tests also reject redirects, cacheable probe responses and invalid bodies.

The queue preflight exposed a Windows archive issue: CRLF line endings in the Procfile prevented Beat and the Telegram session worker from starting under Linux, even when HTTPS readiness returned 200. The repository now preserves LF for the Procfile. The published revision `7b94db4a76ca547b85d13de1201169f4d3aae884` was exported with `core.autocrlf=true` and passed `check_empty_launch --workers` on a disposable PostgreSQL and Redis stack after receiving new Beat heartbeats from both queues. When the session worker was stopped, the check reported the missing `telegram-session` heartbeat while public readiness and the default queue remained healthy.

The packaged revision `fc27eed0bd81d9250e7316bbdff36696c3d8b115` passed the extended empty-launch preflight on PostgreSQL 16, Redis, both worker queues, and trusted HTTPS through nginx. It verified an actual shared Redis counter and wrote, verified and removed the synthetic staging probe. A deliberately impossible free-space reserve then caused the staging probe to fail as expected, with no remaining probe file. The account table was empty and onboarding was closed throughout these preflight checks.

## Packaged runtime rehearsal

The Docker and Procfile commands share a threaded Gunicorn configuration. In an isolated Linux container, both a slow upload and a slow download completed with a two-second worker heartbeat timeout, and liveness responded during both requests. The previous sync worker was killed by the timeout in the same fixture. The fixture uses synthetic HTTP traffic. Hosted transfer limits still require verification on the deployment.

The reviewed Dockerfile built the server and web client from an exported release tree. On a private Docker network with PostgreSQL 16 and Redis, Gunicorn returned liveness 200 and readiness 503 before migrations. Readiness changed to 200 after migrations, the frontend JavaScript loaded, and the launch check confirmed zero users and closed registration. The packaged Procfile processes recorded Beat heartbeats from both worker queues. The packaged PostgreSQL 16 tools dumped and restored that database, and the restored database passed the same launch check. The image excluded the synthetic private files seeded in its build context.

The Railway-style single-host entrypoint also passed in a disposable Linux container with a shared volume, separate Celery worker identities and Beat. Both queues delivered new heartbeats. A deliberate session-worker shutdown made the supervisor exit nonzero, and the restarted service passed the empty-launch preflight again. A synthetic SDK upload and download matched SHA-256 after restart. SIGTERM then stopped the four processes with a successful supervisor exit. No paid hosting resources were provisioned. See the [Railway deployment configuration](../../guides/RAILWAY.md).

## Offsite database backups

A disposable MinIO test uploaded encrypted synthetic archives through both single-part and multipart writes, then attempted to upload different archives at the same keys. Both attempts returned a conditional-write conflict. Fresh downloads confirmed the original SHA-256 hashes, the replacement archives remained on local disk, and no unfinished multipart uploads remained. Regression tests assert the write preconditions and multipart cleanup. [S3 conditional writes](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html)

## Release dependency audit

The advisory checks reported no known vulnerabilities for the frontend lockfile, the SDK's five required dependency floors, or the server's 51 declared pins. Auditing the installed container separately found advisories for the inherited setuptools 79.0.1. The rebuilt image uses setuptools 84.1.0, passed `pip check`, and produced no known findings across its 59 installed Python distributions. [Setuptools advisory](https://github.com/advisories/GHSA-xmj3-9gf7-h52w)

## Public source

SDK 0.2.1 limits the time spent sleeping between polls to the remaining wait budget and ignores non-finite server polling hints. Malformed acceptance and polling responses preserve the request key or task ID needed for recovery. The web quickstart pins the 0.2.1 wheel checksum. [SDK 0.2.1 release](https://github.com/mxyptlik/telestore-python/releases/tag/v0.2.1)

The release uses two new Git histories for the [server and web client](https://github.com/mxyptlik/telestore-server) and the [standalone Python SDK](https://github.com/mxyptlik/telestore-python). Both repositories accept private vulnerability reports. The server includes the SDK source used by its integration checks. The source export omitted private runtime state and archived QA evidence and planning attachments. The historical repository remains private. The SDK wheel and source distribution were built as version 0.2.0.

The SDK wheel and source archive both include the MIT license. The built web distribution carries the two Geist font binaries alongside their SIL Open Font License notices.

A test Docker build using synthetic files exposed a gap between Git and Docker ignore matching. Nested credentials, Telegram sessions and database files entered the old context. The recursive rules exclude these fixtures and keep the public environment examples. CI uses an actual Docker build and local export to check what enters the image. Build only from a reviewed source checkout. [Docker ignore syntax](https://docs.docker.com/build/concepts/context/#dockerignore-files)

SDK 0.2.0 is available as a versioned wheel and source archive with SHA-256 checksums. The build came from the tagged commit and passed strict package validation with Twine 7. Anonymous downloads matched the release checksums. Separate clean environments installed both distributions, passed the dependency check, and imported `TeleStoreClient` from version 0.2.0. The web quickstart pins the wheel checksum. [GitHub release](https://github.com/mxyptlik/telestore-python/releases/tag/v0.2.0)

The SDK repository's [publication workflow](https://github.com/mxyptlik/telestore-python/actions/runs/50370488932) verified the tagged source and the published 0.2.1 wheel and source archive, and uploaded the verified distributions as a workflow artifact. After the PyPI project owner registered the Trusted Publisher, the [manual publication run](https://github.com/mxyptlik/telestore-python/actions/runs/50375099249) published both distributions successfully. Their PyPI SHA-256 hashes matched the reviewed GitHub release, and a clean installation imported SDK 0.2.1 successfully. [PyPI release history](https://pypi.org/project/telestore/#history)

When Docker Hub throttled the PostgreSQL image pull, the public Python check failed before any tests ran. The workflow now starts PostgreSQL on the Ubuntu 24.04 runner and queries its major version over the same TCP connection used for the database suite. [GitHub runner software](https://github.com/actions/runner-images/blob/main/images/ubuntu/Ubuntu2404-Readme.md#postgresql)

The public SDK 0.2.2 source commit passed both Python 3.10 and 3.12 checks ([SDK CI](https://github.com/mxyptlik/telestore-python/actions/runs/50384118893)). The matching server commit passed all four public checks, including 521 SQLite tests and 530 PostgreSQL 16 tests with 61 passing subtests in each database suite, the web build, Python 3.10 SDK checks and the container-context check ([server CI](https://github.com/mxyptlik/telestore-server/actions/runs/50384127287)). SQLite skipped ten cases and PostgreSQL skipped one; both emitted one warning.

The tagged [SDK 0.2.2 release](https://github.com/mxyptlik/telestore-python/releases/tag/v0.2.2) contains the exact reviewed wheel and source archive. The [Trusted Publisher run](https://github.com/mxyptlik/telestore-python/actions/runs/50384804894) reran SDK tests, verified the distributions and successfully published both to [PyPI](https://pypi.org/project/telestore/0.2.2/). PyPI reported the same SHA-256 checksums as the release. An anonymous wheel download matched the tested checksum, installed in a clean Python 3.14 environment, passed pip check, and exposed both resumable methods. The simple index initially listed only older versions immediately after publication. The full-capacity live Telegram transfer on the selected hosting provider and the empty production database preflight remain release gates for onboarding.
