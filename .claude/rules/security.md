# Security

- Validate input format and bounds at trust boundaries. Check permissions before accessing data or executing a task. Verify scope when a user, tenant, or role changes.
- Load runtime credentials from the environment variables or secrets manager designated by the repository. Include variable names and descriptions in example configurations and documentation.
- Check whether credentials, real personal data, or internal error details could reach user-facing responses, logs, or verification evidence. Use synthetic or redacted values in evidence intended for sharing.
- Use least privilege for external calls, file access, and automation tokens. Keep code and inputs from untrusted pull requests out of environments with write permissions or secrets.
- Review failure impact, recovery, and migration steps for data migrations, permission changes, and new transfer paths.
