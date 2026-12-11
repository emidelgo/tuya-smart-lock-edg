# Validator review (release gate)

The two `.yaml.example` files are historical/manual examples, NOT executable workflows. Do not copy them into `.github/workflows` unchanged.

Official definitions:
- https://github.com/hacs/action/blob/main/action.yml — uses `docker://ghcr.io/hacs/action:main`.
- https://github.com/home-assistant/actions/blob/master/hassfest/action.yml — runs `ghcr.io/home-assistant/hassfest` without an immutable digest.

A full SHA of either wrapper does not pin the image it pulls. Full upstream SHAs and verified image digests could not be retrieved in the review environment; no placeholders are used in live CI. Before reactivation:

1. Resolve the upstream commit via its official GitHub repository; review the action definition and scripts at that exact commit.
2. Resolve and verify the corresponding official image digest with your trusted container tooling; inspect provenance and source/build linkage. Record commit, digest, date and platform in the pull request.
3. Use a reviewed wrapper that references `image@sha256:<verified digest>` (not a tag). Preserve upstream required parameters and validation semantics. Use a fresh isolated runner, minimal read permissions, no repository secrets, checkout with `persist-credentials: false`, and no PR comments unless explicitly required and reviewed.
4. Test validation on a controlled branch; review logs and image provenance before enabling any automatic execution. No `pull_request_target` for untrusted code.
5. Keep dependency updates under manual review. Runner images, Python distributions and transitive tooling remain outside the scope of the direct-action pin check.

Official validator documentation: https://www.hacs.dev/docs/publish/action/ and https://github.com/home-assistant/actions#hassfest.
