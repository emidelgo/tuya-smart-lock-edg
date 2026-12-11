# Security policy

EDG is a community fork, not an official Tuya or Home Assistant integration.
Candidate releases are not production-certified. Test on a controlled device.

Report suspected vulnerabilities privately using GitHub private vulnerability
reporting if enabled. If unavailable, open a public issue requesting a private
contact channel without disclosing the vulnerability, credentials, device IDs,
logs, or exploitable details. Never post access secrets, tokens or tickets.

Before merging or releasing: review code and workflow diffs, run offline tests,
review and pin external actions (including transitive dependencies when possible),
run HACS/hassfest and test in a real Home Assistant instance with a controlled
lock. Never treat a cloud state as independent proof of a physical bolt position.
Use a separate Tuya project with minimum permissions and protect HA backups.
If credentials are exposed, revoke/rotate them and review cloud access history.
