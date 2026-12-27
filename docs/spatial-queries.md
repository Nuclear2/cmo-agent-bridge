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

Call `cmo_terrain_point` (`terrain.point`) for a single sample, or `cmo_terrain_batch`
(`terrain.batch`) with one ordered array. Both need a live Lua read window. A saved file
alone cannot service these queries. Coordinates use decimal degrees.

```json
{"items":[
  {"query_id":"west","latitude":-40.0,"longitude":-30.0},
  {"query_id":"east","latitude":27.0,"longitude":10.0}
]}
```

Both return elevation, slope, land-cover data, `is_land`, and the reason for that classification.
The bridge estimates `is_land` from the cover code first: zero counts as water, a positive
integer as land, including below sea level. If cover is missing or invalid, it uses
`elevation_m > 0`. Inspect `classification_reason` and the raw cover fields; CMO does not
guarantee these classifications for all builds. Missing slope or cover is null. Neither
operation computes range, line of sight, or whether a whole route is navigable.

## CMO API references

- [`World_GetElevation`](https://commandlua.github.io/assets/Function_World_GetElevation.html)
- [`World_GetLocation`](https://commandlua.github.io/assets/Function_World_GetLocation.html)

## Live validation

- [Original contribution by keymaster4225](https://github.com/Nuclear2/cmo-agent-bridge/pull/2):
  retail CMO Build 1825.15, including a batch of 81 and a multibyte query ID.
- Steam CMO v1.10 Build 1900.27, ordinary player mode, via stdio MCP: one land sample
  returned 545 m with cover code 16. A 100-point batch reproduced that sample and returned
  −4,311 m with missing cover at the ocean point. Order and a 128-byte UTF-8 ID survived
  the round trip. Single-run wall times were 1.73 s and 2.06 s, not performance guarantees.

Both operations are read-only. The polling event still advances scenario time while reading.
The below-sea-level land case with explicit positive cover is covered by a Lua fixture.
