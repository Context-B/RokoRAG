namespace RokoRAG.Agent.Audit;

internal static class AuditMessage
{
    public static string Format(AuditEvent e)
    {
        if (e.Keycloak is { } source) return KeycloakMessage(e, source);
        var lines = new List<string>();
        var (request, completed, explanation) = Describe(e);
        lines.Add(e.Action == AuditAction.ApplicationAudit ? ApplicationSummary(e) : e.Outcome switch
        {
            "attempt" => $"A request was made to {request}.",
            "succeeded" => completed,
            "failed" => $"Native could not confirm completion of the request to {request}.",
            "denied" => completed,
            "observed" => completed,
            _ => $"Native recorded an event concerning a request to {request}."
        });
        lines.Add(e.ApplicationAction == "document.read"
            ? "Native checked the signed-in Windows account's permission before streaming the source document. A completed stream does not establish that the browser saved or opened the document."
            : explanation);
        if (e.Outcome == "attempt") lines.Add("This records the request, not its completion. Look for a later event with the same operation reference.");
        if (e.Reason == "OPERATION_DID_NOT_COMPLETE")
            lines.Add("The operation did not finish normally. This does not establish whether any changes were made.");
        else if (e.Reason == "CREDENTIAL_UNAVAILABLE") lines.Add("The requested credential or encryption key is not available.");
        else if (e.Reason == "STATUS_FAILED") lines.Add("Native could not determine whether the requested credential or encryption key is available.");
        else if (e.Reason is not ("REQUESTED" or "COMPLETED" or "ACCESS_REJECTED" or "AGGREGATED_REJECTIONS" or
            "NATIVE_STARTED" or "NATIVE_STOPPED" or "STATUS_CHECK" or "PRIOR_RECORDING_OUTAGE" or "RECORDING_RECOVERED" or "OPERATION_DID_NOT_COMPLETE"))
            lines.Add($"Reported reason code: {e.Reason}");
        if (e.Reason == "AGGREGATED_REJECTIONS") lines.Add($"This event summarizes {e.Count} rejected requests.");
        if (e.FirstOccurrence is { } first) lines.Add($"Period began (UTC): {first.UtcDateTime:O}");
        if (e.LastOccurrence is { } last) lines.Add($"Period ended (UTC): {last.UtcDateTime:O}");
        if (e.Actor.User is { } user)
        {
            lines.Insert(0, user.Kind == "user" ? $"User: {user.Username}" : user.Kind == "system" ? "Initiated by: a scheduled or system operation." : "Initiating user: unavailable.");
            if (user.Kind == "user")
            {
                lines.Add($"User identity issuer: {user.Issuer}");
                lines.Add($"User identity reference: {user.Subject}");
                lines.Add($"Session reference: {user.SessionId}");
            }
        }
        lines.Add(Actor(e.Actor));
        if (e.Actor.WindowsSid is { } sid) lines.Add($"Verified Windows user SID: {sid}");
        if (e.Target is { } target) lines.Add(Target(e.Action, target));
        if (e.Action == AuditAction.ApplicationAudit) lines.Add($"Application event code: {e.ApplicationAction}");
        lines.Add($"Operation reference: {e.OperationId:D}");
        lines.Add($"Event reference: {e.EventUuid:D}");
        return string.Join("\n", lines);
    }

    private static (string Request, string Completed, string Explanation) Describe(AuditEvent e)
    {
        string key = e.Target?.EndsWith(":database-tde-keyring", StringComparison.Ordinal) == true ? "database encryption keyring" :
            e.Target?.EndsWith(":backup-repository-passphrase", StringComparison.Ordinal) == true ? "backup repository passphrase" : "encryption key";
        string keyPurpose = key switch {
            "database encryption keyring" => "The application uses this keyring to protect its database.",
            "backup repository passphrase" => "The application uses this passphrase to access its encrypted backup repository.",
            _ => "Native manages this key on behalf of the application." };
        return e.Action switch
        {
            AuditAction.CredentialStore => ("store an external service credential", "Native stored an external service credential.", "The credential is held by Native for authorized application requests; its secret value is not included in this event."),
            AuditAction.CredentialResolve => ("retrieve an external service credential", "Native retrieved an external service credential for the application.", "The authenticated application requested a credential used to access an external service. This event does not establish whether the external service was accessed."),
            AuditAction.CredentialStatusFailure => ("check whether an external service credential is available", "Native could not confirm that an external service credential is available.", "This is a credential availability check, not a successful retrieval."),
            AuditAction.KeyStore => ($"store the application's {key}", $"Native completed the request to store the application's {key}.", $"{keyPurpose} An existing stored key is not overwritten by this operation."),
            AuditAction.KeyResolve => ($"retrieve the application's {key}", $"Native retrieved the application's {key}.", $"{keyPurpose} This records key retrieval, not creation, rotation, or subsequent use of the key."),
            AuditAction.KeyStatusFailure => ($"check whether the application's {key} is available", $"Native could not confirm that the application's {key} is available.", keyPurpose),
            AuditAction.PairingCode => ("create an application pairing code", "Native created an application pairing code.", "The code allows an application to request enrollment with this Native service. Creating the code does not mean an application has enrolled; the code itself is not logged."),
            AuditAction.Enrollment => ("enroll an application with Native", "An application enrolled with Native.", "Enrollment establishes the application's authenticated connection to this Native service."),
            AuditAction.PairingReplacement => ("replace an application's pairing", "Native completed an application pairing replacement.", "The replacement enrolls an application in place of a previously paired application."),
            AuditAction.ControllerRevocation => ("revoke an application's access to Native", "Native revoked an application's access.", "Revocation removes the application's authorization through that controller registration."),
            AuditAction.CertificateRenewal => ("renew an application's authentication certificate", "Native renewed an application's authentication certificate.", "This certificate identifies the application when it connects to Native."),
            AuditAction.CertificateRevocation => ("revoke an authentication certificate", "Native revoked an authentication certificate.", "Revocation prevents the identified certificate from being accepted for authentication by Native."),
            AuditAction.IssuerRetirement => ("retire a certificate issuer", "Native retired a certificate issuer.", "Retiring an issuer removes trust in certificates issued by it."),
            AuditAction.IssuerCertificate => ("prepare Native's certificate-signing identity", "Native prepared its certificate-signing identity.", "This identity is used to issue certificates for trusted connections. The operation may create or renew it."),
            AuditAction.ServingCertificate => ("prepare Native's server certificate", "Native prepared its server certificate.", "The server certificate identifies Native to connecting clients. The operation may create or renew it."),
            AuditAction.CertificateIssued => ("issue an application authentication certificate", "Native issued an application authentication certificate.", "Certificate issuance alone does not establish that the enclosing enrollment or renewal operation completed."),
            AuditAction.IdentityInitialize => ("initialize Native's machine identity", "Native initialized its machine identity.", "The identity and cryptographic keys establish this Native installation's trust relationship with applications."),
            AuditAction.IdentityReset => ("reset Native's machine identity", "Native reset its machine identity.", "A completed reset removes the established trust identity. Applications then need to be paired again before trusted access can resume."),
            AuditAction.AuthenticationDenied => ("authenticate a connection to Native", "Native rejected a connection because its identity could not be authenticated.", "The request did not establish an identity that Native accepts."),
            AuditAction.AuthorizationDenied => ("access a protected Native operation", "Native denied access to a protected operation.", "The request was not permitted by Native's access policy."),
            AuditAction.LocalAdministration => Administration(e.Target),
            AuditAction.Started => ("start the Native service", "The Native service started.", "Native began running its background service. This event alone does not establish that every application dependency is ready."),
            AuditAction.Stopped => ("stop the Native service", "The Native service is stopping.", "Native recorded this event during an orderly shutdown. It does not report an unexpected process termination."),
            AuditAction.RecordingRecovered => ("resume audit recording", "Native resumed recording audit events.", "Windows audit recording succeeded again after an earlier recording failure."),
            AuditAction.RecordingUnavailable => ("record audit events", "Native detected an earlier period when audit recording was unavailable.", "This notice was written after recording recovered. Events that could not be recorded during the outage are not reconstructed."),
            AuditAction.Probe => ("check audit recording", "Native wrote an audit recording check.", "A readiness check requested this event. The check succeeds only after Native can read the event back from Windows Event Log."),
            AuditAction.ApplicationAudit => ("record an application-reported event", "Native recorded an application-reported event.", "The authenticated Docker application supplied the reported outcome. Native confirms recording, not independent verification of the application operation."),
            _ => ("perform a Native operation", "Native recorded an audit event.", "The event's structured Details identify the operation.")
        };
    }

    private static string KeycloakMessage(AuditEvent e, KeycloakAuditSource k)
    {
        var operation = k.EventType.Replace('_', ' ').ToLowerInvariant();
        var resource = k.ResourceType switch {
            "USER" => "a user account", "CLIENT" => "an application's sign-in configuration",
            "REALM" => "an identity realm's configuration", "GROUP" => "an account group",
            "REALM_ROLE" or "CLIENT_ROLE" => "an access role",
            _ => "an identity resource (" + k.ResourceType.Replace('_', ' ').ToLowerInvariant() + ")" };
        var adminAction = k.ResourceAction switch {
            "reset-password" => "reset an account's password", "logout" => "end an account's active sessions",
            "execute-actions-email" => "send an account an authentication-action email",
            "send-verify-email" => "send an email-address verification request",
            "impersonation" => "act as another user",
            _ => k.EventType switch { "CREATE" => "create " + resource, "UPDATE" => "change " + resource,
                "DELETE" => "delete " + resource, _ => "perform an administrator action on " + resource } };
        var summary = e.ApplicationAction == "keycloak.admin"
            ? $"Keycloak reported an administrator's request to {adminAction}."
            : k.EventType switch {
                "LOGIN" => "Keycloak reported a successful sign-in.",
                "LOGIN_ERROR" => "Keycloak rejected a sign-in attempt. This does not establish the identity of the person who attempted it.",
                "LOGOUT" => "Keycloak reported a sign-out.",
                "CLIENT_LOGIN" => "Keycloak authenticated an application account.",
                "CLIENT_LOGIN_ERROR" => "Keycloak rejected an application's authentication attempt.",
                "USER_DISABLED_BY_TEMPORARY_LOCKOUT" => "Keycloak temporarily locked an account after repeated authentication failures.",
                "USER_DISABLED_BY_PERMANENT_LOCKOUT" => "Keycloak locked an account after repeated authentication failures; an administrator must review it.",
                "UPDATE_PASSWORD" or "UPDATE_CREDENTIAL" => "Keycloak reported a change to an account's sign-in credentials.",
                "RESET_PASSWORD" => "Keycloak reported a password reset.",
                "UPDATE_TOTP" or "REMOVE_TOTP" or "REMOVE_CREDENTIAL" => "Keycloak reported a change to an account's authentication methods.",
                _ => $"Keycloak reported a security event: {operation}." };
        var lines = new List<string> { summary,
            e.Outcome == "failed" ? "Keycloak reported that the action failed." : "Keycloak reported that the action succeeded.",
            "Native confirms recording this Keycloak report, not independent verification of the action.",
            $"Identity realm: {k.RealmName}",
            $"Original event time (UTC): {k.OccurredAt.UtcDateTime:O}",
            $"Recorded by Native (UTC): {e.Timestamp.UtcDateTime:O}" };
        if (k.ActorUserId.Length > 0)
        {
            lines.Add($"Account reference reported by Keycloak: {k.ActorUserId}");
            if (k.ActorDisplayName.Length > 0) lines.Add($"Account name at forwarding time: {k.ActorDisplayName}");
            lines.Add($"Account realm reference: {k.ActorRealmId}");
        }
        else lines.Add("No verified account identity was available for this event.");
        if (k.ClientId.Length > 0) lines.Add($"Client reference: {k.ClientId}");
        if (k.ResourceId.Length > 0) lines.Add($"Affected resource reference: {k.ResourceId}");
        lines.Add($"Keycloak event reference: {k.EventId}");
        lines.Add("Delivery may be repeated after an interrupted acknowledgement; repeated event references identify the same report.");
        lines.Add(Actor(e.Actor));
        lines.Add($"Event reference: {e.EventUuid:D}");
        return string.Join(Environment.NewLine, lines);
    }

    private static (string, string, string) Administration(string? command)
    {
        string operation = command switch {
            "create-pairing-code" => "create an application pairing code",
            "list-encryption-keys" => "list the encryption key references held by Native",
            "deregister-application" => "revoke an application's access to Native",
            "revoke-certificate" => "revoke an authentication certificate",
            "retire-issuer" => "retire a certificate issuer",
            _ => "perform a local administration command" };
        return (operation, $"Native completed a local administrator's request to {operation}.",
            "The request arrived through Native's local administration interface. The Windows account identifier below identifies the caller.");
    }

    private static string ApplicationSummary(AuditEvent e)
    {
        if (e.ApplicationAction == "transport.probe")
            return "Native received an audit transport check from the Docker application.";
        string? operation = e.ApplicationAction switch {
            "document.read" => "read a source document",
            "session.login" => "sign in to the administration Console",
            "session.logout" => "sign out of the administration Console",
            "access.denied" => "access a protected application operation",
            "provider.save" => "save an AI provider configuration",
            "provider.delete" => "remove an AI provider configuration",
            "configuration.change" => "change the application's configuration",
            "index.start" => "start an indexing job",
            "index.complete" => "finish processing an indexing job",
            "index.activate" => "make a rebuilt search index available for searches",
            "identity.settings" => "change application access or sign-in settings",
            "identity.approve" => "approve a personal connector or document browser session",
            "https.settings" => "change the application's HTTPS configuration",
            "index.cancel" => "cancel an indexing job",
            "index.resume" => "resume an indexing job",
            "index.settings" => "change indexing settings",
            "index.request" => "apply an indexing request (job completion is recorded separately)",
            "storage.settings" => "change a storage source configuration",
            "backup.configure" => "change encrypted backup settings",
            "backup.start" => "request an encrypted backup",
            "backup.create" => "create an encrypted backup package",
            "backup.deliver" => "deliver and verify an encrypted backup at its configured destination",
            "backup.restore" => "restore the application from an encrypted backup",
            "backup.cancel" => "cancel a backup operation",
            _ => null };
        if (e.ApplicationAction is "configuration.change" or "index.request" or "storage.settings")
            operation = e.Target?.Split(':')[0] switch {
                "save_docling_ocr_config" or "set_docling_ocr" => "change whether scanned documents use optical character recognition",
                "save_docling_options_config" or "set_docling_parsing_options" => "change document parsing options",
                "save_docling_enrichments_config" or "set_docling_enrichments" => "change code and formula extraction options",
                "create_watched_folder" => "add a folder for indexing",
                "update_watched_folder" => "change a watched folder's indexing rules",
                "delete_watched_folder" => "remove a watched folder from the indexing configuration",
                "create_storage_source" => "add a storage source",
                "native_storage_action" => "change a Native storage source or its access configuration",
                "update_index" => "queue an update of the selected folder's search index",
                "full_reindex" => "queue a full re-index of the selected folder",
                "cancel_bulk_index_job" => "cancel the identified indexing job",
                "resume_bulk_index_job" => "resume the identified indexing job",
                "save_sync_schedule" => "save a watched folder's automatic indexing schedule",
                "delete_sync_schedule" => "remove a watched folder's automatic indexing schedule",
                "clear_completed_counters" => "clear completed indexing counters from the status display",
                "apply_embedding_config" or "save_embedding_config" or "select_fastembed_model" => "select the model and settings used to build the search index",
                "save_embedding_route" => "choose whether embeddings use a local or cloud model",
                "clear_cloud_embedding_selection" => "clear the saved cloud embedding selection",
                "start_index_operation" => "queue a search index rebuild",
                "activate_partial_index" => "publish a rebuilt index with explicitly accepted incomplete coverage",
                "manage_prior_index" => "manage a retained prior search index",
                "save_index_retention" => "change how long prior search indexes are retained",
                "resume_embedding_rebuild" => "resume a search index rebuild",
                "cancel_embedding_rebuild" => "cancel a search index rebuild",
                "download_fastembed_model" => "download a local embedding model",
                "delete_fastembed_model" => "delete a downloaded local embedding model",
                "create_model" => "add an AI model configuration",
                "update_model" => "update an AI model configuration",
                "delete_model" => "remove an AI model configuration",
                "direct_settings" => "change direct MCP client access",
                "citation_settings" => "change source document link settings",
                _ => operation };
        if (operation is not null) return e.Outcome switch {
            "attempt" => $"A request was made to {operation}.",
            "succeeded" => $"The request to {operation} completed successfully.",
            "denied" => $"Permission to {operation} was denied.",
            "failed" => $"The request to {operation} did not finish successfully. Inspect the result before retrying.",
            _ => $"An event was recorded concerning a request to {operation}." };
        return e.Outcome switch {
            "attempt" => "The Docker application reported that it is attempting an operation.",
            "succeeded" => "The Docker application reported that an operation completed successfully.",
            "failed" => "The Docker application reported that an operation failed.",
            "denied" => "The Docker application reported that access was denied.",
            _ => "The Docker application reported an event for the audit log." };
    }

    private static string Actor(AuditActor actor) => actor.Kind switch {
        "system" => "Initiated by: the Native service itself.",
        "controller" => $"Requesting application controller ID: {actor.Id}",
        "windows-sid" => $"Requesting Windows account security identifier (SID): {actor.Id}",
        "pairing-authorization" => $"Pairing authorization reference: {actor.Id}",
        "unauthenticated" => "Requester: no authenticated identity was established for this event.",
        _ => $"Requester identity reference: {actor.Id ?? "not available"} (identity type: {actor.Kind})"
    };

    private static string Target(AuditAction action, string target)
    {
        if (action is AuditAction.KeyStore or AuditAction.KeyResolve or AuditAction.KeyStatusFailure)
            return $"Installation ID: {target.Split(':')[0]}";
        string label = action switch {
            AuditAction.CredentialStore or AuditAction.CredentialResolve or AuditAction.CredentialStatusFailure => "Credential reference",
            AuditAction.Enrollment or AuditAction.PairingReplacement or AuditAction.ControllerRevocation or AuditAction.CertificateRenewal or AuditAction.CertificateIssued => "Affected application controller ID",
            AuditAction.PairingCode => "Application controller being replaced",
            AuditAction.IdentityInitialize or AuditAction.IdentityReset or AuditAction.IssuerCertificate or AuditAction.ServingCertificate => "Native installation ID",
            AuditAction.CertificateRevocation => "Certificate issuer and serial reference",
            AuditAction.IssuerRetirement => "Certificate issuer reference",
            AuditAction.LocalAdministration => "Administration command reference",
            AuditAction.ApplicationAudit => "Application-reported target reference",
            _ => "Affected object reference" };
        return $"{label}: {target}";
    }
}
