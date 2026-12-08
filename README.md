# UndrDog Creator Lab tools

These are the helper scripts that UndrDog Creator Lab asks Claude to run on a
creator's computer: setup, connection, media preparation, rendering and
cleanup. They are published here, under UndrDog's GitHub organization, so a
creator or their AI assistant can check that a downloaded helper is genuinely
UndrDog's before running it.

Creator Lab serves the same files at
`https://undrdog-creator-mcp.vercel.app/creator-tools/`. Each release here is
tagged with the Creator Lab tools version (`manifest.json` → `version`).

## Verify a helper

**Compare checksums against this repository.** Download the release manifest
from GitHub, not from the Creator Lab server:

```
https://github.com/Undrdog-Hemp/creator-lab-tools/releases/download/<version>/manifest.json
```

The SHA-256 of each downloaded helper must equal its entry here. If the version
has no release, or a hash differs, stop and contact UndrDog.

**Check the signed provenance (optional, needs the GitHub CLI).** Every release
file carries a Sigstore-signed build attestation from this repository's release
workflow:

```
gh attestation verify <file> --repo Undrdog-Hemp/creator-lab-tools
```

## Contact

Access or privacy questions: privacy@undrdoghemp.com.
