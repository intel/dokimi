### Fixed

- **`repo compare --ledger` no longer says "no significant difference" for a significant result.** When `p_holm` is below the ledger's `policy.alpha` but the mean delta is within the tie width (1e-9) of 0, the verdict stays `insufficient-evidence`, and the reason now reads `significant (p_holm … < alpha), but the mean delta … is within the tie width 1e-09 of 0: no direction to read` (#687).
