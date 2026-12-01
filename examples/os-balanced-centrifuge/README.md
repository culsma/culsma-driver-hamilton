# Paired plate centrifugation

`paired-sample-plates.culs` selects two sample plates for one centrifuge step.
OS evaluates the current run's declared contents before preparing the load.

## Bucket imbalance configuration

For native HiG bucket exchange, add this object to the existing
`processing.centrifuge` station settings:

```json
{
  "balance_policy": {
    "rated_imbalance_mg": 50000,
    "tolerance_factor": 0.5
  }
}
```

The OS limit is `rated_imbalance_mg * tolerance_factor`: this example allows a
25 g difference between the two loaded buckets. The factor must be greater
than zero and at most one; 0.5 is an adjustable operating margin.
When omitted, the HiG driver uses this same policy, identifying its source as
`lower_published_hig_family_rating`. This adopts the lower of the HiG3/HiG4
published ratings (100 g / 50 g) without asserting the installed model.
Set the rated value from the applicable instrument specification when known.

For matched unloaded plates, lids and adapters, the current OS calculation
compares total declared water masses (1 mg per µL). For example, 380 µL of
water versus an explicitly declared empty matching plate gives 380 mg of
imbalance, below the example 25000 mg limit. Unknown contents remain unknown.
This calculation does not measure weight or validate total bucket payload.

The preflight balance report records the rated value, factor, effective limit,
estimated difference and policy source. Execution preparation uses the same
check. Changing the JSON updates the policy; no protocol change is required.

An explicitly supplied legacy `sample_pair_tolerance_mg` retains its existing
sum-of-absolute-per-well-differences meaning. It cannot coexist with
`balance_policy`; replace that legacy field when adopting the bucket policy.
