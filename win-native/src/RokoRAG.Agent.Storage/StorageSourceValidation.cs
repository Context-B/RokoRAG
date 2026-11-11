// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

namespace RokoRAG.Agent.Storage;

public static class StorageSourceValidation
{
    public static StorageSource NormalizeAndValidate(StorageSource source)
    {
        if (!Enum.IsDefined(source.Provider) || !Enum.IsDefined(source.LocatorKind) ||
            !Enum.IsDefined(source.AuthenticationMode) || !Enum.IsDefined(source.Lifecycle) ||
            source.SourceId == Guid.Empty || source.Revision == 0 ||
            source.DisplayName is null || source.ConfiguredPath is null)
            throw new StorageSourceValidationException("Invalid source identity, enum value, or required field.");
        if (source.Lifecycle == StorageSourceLifecycle.Removed)
        {
            return source with
            {
                ConfiguredPath = string.Empty,
                CredentialId = null,
                AuthenticationMode = StorageAuthenticationMode.ServiceContext,
                ActivationReasonCode = null
            };
        }

        Dictionary<string, string> errors = [];
        string displayName = source.DisplayName.Trim();
        string path = source.ConfiguredPath.Trim();

        if (displayName.Length is < 1 or > 200)
        {
            errors[nameof(source.DisplayName)] =
                "Display name must contain between 1 and 200 characters.";
        }

        if (path.Length is < 3 or > 32767 || path.Contains('\0'))
        {
            errors[nameof(source.ConfiguredPath)] = "The configured path is invalid.";
        }

        bool looksUnc = path.StartsWith("\\\\", StringComparison.Ordinal) ||
            path.StartsWith("//", StringComparison.Ordinal);
        string windowsPath = path.Replace('/', '\\');
        if (windowsPath.StartsWith(@"\\?\", StringComparison.Ordinal) || windowsPath.StartsWith(@"\\.\", StringComparison.Ordinal))
            errors[nameof(source.ConfiguredPath)] = "Device paths are not supported.";
        if (looksUnc && windowsPath.Split('\\', StringSplitOptions.RemoveEmptyEntries).Length < 2)
            errors[nameof(source.ConfiguredPath)] = "UNC sources require a server and share.";
        bool looksDrivePath = path.Length >= 3 &&
            char.IsAsciiLetter(path[0]) &&
            path[1] == ':' &&
            path[2] is '\\' or '/';

        if (source.Provider == StorageProviderKind.LocalNtfs &&
            (source.LocatorKind != StorageLocatorKind.LocalPath ||
             !looksDrivePath || looksUnc))
        {
            errors[nameof(source.LocatorKind)] =
                "Local NTFS sources require an absolute local drive path.";
        }

        if (source.Provider == StorageProviderKind.Smb)
        {
            bool validSmbLocator =
                (source.LocatorKind == StorageLocatorKind.UncPath && looksUnc) ||
                (source.LocatorKind == StorageLocatorKind.MappedDrive && looksDrivePath);
            if (!validSmbLocator)
            {
                errors[nameof(source.LocatorKind)] =
                    "SMB sources require a UNC path or mapped-drive path.";
            }
        }

        if (source.AuthenticationMode == StorageAuthenticationMode.StoredCredential &&
            source.CredentialId is null)
        {
            errors[nameof(source.CredentialId)] =
                "Stored-credential authentication requires an Agent credential ID.";
        }

        if (source.AuthenticationMode == StorageAuthenticationMode.ServiceContext &&
            source.CredentialId is not null)
        {
            errors[nameof(source.CredentialId)] =
                "Service-context authentication cannot reference a stored credential.";
        }

        if (errors.Count > 0)
        {
            throw new StorageSourceValidationException(
                "The storage source configuration is invalid.",
                errors);
        }

        return source with
        {
            DisplayName = displayName,
            ConfiguredPath = path
        };
    }
}
