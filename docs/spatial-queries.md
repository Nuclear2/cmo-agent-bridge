# Read-only terrain query contracts

The bridge provides two CMO-backed terrain reads. Neither changes the scenario. The answers still
come from CMO, so results may differ between CMO builds or databases.

## Common bounds and batch semantics

- Latitude is `-90..90`; longitude is `-180..180`.
- Every batch contains `1..100` items with a unique non-empty `query_id`.
- A `query_id` is at most 128 UTF-8 bytes. Cover text is capped at 256 bytes.
- Results preserve input order and repeat each `query_id` exactly.
- Bad input rejects the whole request. A Lua error, missing result, invalid number, or overlong CMO
  string also fails the whole read. So does an encoded batch result over 48 KiB. Batch operations
  never return a partial result.

## Operations

`terrain.point` reads one latitude/longitude pair. `terrain.batch` reads several identified points.
Both return elevation, slope, land-cover data, `is_land`, and the reason for that classification.
An explicit cover value is authoritative: zero counts as water and a valid nonzero value counts as
land, including below sea level. When cover data is missing or invalid, elevation is the fallback.

## CMO API references

- [`World_GetElevation`](https://commandlua.github.io/assets/Function_World_GetElevation.html)
- [`World_GetLocation`](https://commandlua.github.io/assets/Function_World_GetLocation.html)

## Live validation

These operations were tested in retail CMO `Bv1.09 - Build 1825.15`. The checks covered land,
water, and low and high terrain. Bridge results matched direct Lua calls in the same scenario.
Object counts, score, and scenario time did not change.

Run the matrix again when the supported CMO build changes. Player-context testing is tracked
separately because CMO may expose different Lua capabilities to players and scenario authors.
