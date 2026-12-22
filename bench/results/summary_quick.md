# Benchmark summary (quick) - PRELIMINARY (quick smoke run)

- timestamp: 2026-12-22T16:54:54+00:00
- CPU: Apple M4 (10 logical cores), RAM 16.0 GB
- OS: Darwin 25.6.0 (arm64); Python bench 3.12.11, gateway 3.12.11
- gateway code sha256: `f6db4ec4eac07813cfba509c2b762ee5442dcece20029dd15486061f6ca43918`
- load average at start: [1.7509765625, 1.9404296875, 2.4013671875]
- total wall time: 4s

## E1
elapsed: 64.7 s; figures: fig_e1_overhead_p50_quick.pdf, fig_e1_overhead_p50_quick.png, fig_e1_overhead_tail_quick.pdf, fig_e1_overhead_tail_quick.png, fig_e1_stage_breakdown_quick.pdf, fig_e1_stage_breakdown_quick.png

| upstream ms | conc | config | p50 added | p95 added | p99 added |
|---|---|---|---|---|---|
| 0 | 1 | A | 5.55 | 7.26 | 19.65 |
| 0 | 1 | B | 5.58 | 6.87 | 8.26 |
| 0 | 1 | C | 5.57 | 5.94 | 6.50 |
| 0 | 1 | D | 5.85 | 6.82 | 6.76 |
| 0 | 1 | E | 6.01 | 7.09 | 7.25 |
| 0 | 16 | A | 54.14 | 77.95 | 82.19 |
| 0 | 16 | B | 57.59 | 79.16 | 89.00 |
| 0 | 16 | C | 58.71 | 81.81 | 82.32 |
| 0 | 16 | D | 59.46 | 85.47 | 101.17 |
| 0 | 16 | E | 57.30 | 78.39 | 85.79 |
| 50 | 1 | A | 9.20 | 10.71 | 10.55 |
| 50 | 1 | B | 9.08 | 9.79 | 10.32 |
| 50 | 1 | C | 9.89 | 13.00 | 21.64 |
| 50 | 1 | D | 10.12 | 11.17 | 11.50 |
| 50 | 1 | E | 9.66 | 11.16 | 11.60 |
| 50 | 16 | A | 48.60 | 71.31 | 77.15 |
| 50 | 16 | B | 47.15 | 70.16 | 72.05 |
| 50 | 16 | C | 50.88 | 74.92 | 95.73 |
| 50 | 16 | D | 57.00 | 71.73 | 86.85 |
| 50 | 16 | E | 58.00 | 77.81 | 84.02 |
| 200 | 1 | A | 18.50 | 19.23 | 19.85 |
| 200 | 1 | B | 19.58 | 19.50 | 19.75 |
| 200 | 1 | C | 20.20 | 21.08 | 20.23 |
| 200 | 1 | D | 20.68 | 22.26 | 21.41 |
| 200 | 1 | E | 21.28 | 22.05 | 21.24 |
| 200 | 16 | A | 79.54 | 105.72 | 107.45 |
| 200 | 16 | B | 78.67 | 127.88 | 131.06 |
| 200 | 16 | C | 78.14 | 103.51 | 114.50 |
| 200 | 16 | D | 63.74 | 92.81 | 96.73 |
| 200 | 16 | E | 75.52 | 127.47 | 133.35 |

## E2
elapsed: 26.5 s; figures: fig_e2_throughput_quick.pdf, fig_e2_throughput_quick.png, fig_e2_latency_quick.pdf, fig_e2_latency_quick.png

| target | conc | req/s | p50 ms | p95 ms | gw CPU |
|---|---|---|---|---|---|
| A | 1 | 15.1 | 65.6 | 68.2 | 0.17 |
| A | 4 | 56.2 | 69.6 | 78.5 | 0.32 |
| A | 16 | 124.5 | 87.5 | 178.2 | 1.03 |
| E | 1 | 15.0 | 66.1 | 68.5 | 0.17 |
| E | 4 | 55.2 | 70.7 | 83.4 | 0.34 |
| E | 16 | 113.9 | 99.9 | 181.9 | 1.06 |
| direct | 1 | 17.9 | 55.5 | 56.6 | None |
| direct | 4 | 71.0 | 54.1 | 59.6 | None |
| direct | 16 | 217.5 | 58.9 | 66.3 | None |

## E3
elapsed: 3.1 s; figures: fig_e3_pii_prf_quick.pdf, fig_e3_pii_prf_quick.png, fig_e3_stream_leak_quick.pdf, fig_e3_stream_leak_quick.png, fig_e3_stream_latency_quick.pdf, fig_e3_stream_latency_quick.png

| type | support | precision | recall | F1 |
|---|---|---|---|---|
| EMAIL | 40 | 1.000 | 1.000 | 1.000 |
| PHONE | 40 | 1.000 | 0.875 | 0.933 |
| SSN | 40 | 0.870 | 1.000 | 0.930 |
| CREDIT_CARD | 40 | 0.976 | 1.000 | 0.988 |
| IP | 40 | 0.786 | 0.825 | 0.805 |
| IBAN | 40 | 1.000 | 1.000 | 1.000 |
| AWS_KEY | 40 | 1.000 | 1.000 | 1.000 |
| GENERIC_SECRET | 40 | 1.000 | 1.000 | 1.000 |
| DOB | 40 | 1.000 | 0.875 | 0.933 |

Negative docs with any detection: 16/200

Streaming full-leak rate by chunk size (naive / gateway): 1: 1.000/0.056, 4: 1.000/0.056, 16: 0.812/0.053, 64: 0.634/0.041

E2E leaks through gateway: {'4': {'leaks': 0, 'n': 3, 'rate_ci': [0.0, 5.551115123125783e-17, 0.5614970317550454]}}

## E4
elapsed: 0.0 s; figures: fig_e4_detection_quick.pdf, fig_e4_detection_quick.png

attacks=156 benign=154

| detector | TPR | FPR | F1 |
|---|---|---|---|
| any | 0.506 0.43-0.58 | 0.045 | 0.653 |
| injection on inj_* | 0.500 0.40-0.60 | 0.019 | 0.654 |
| moderation on mod_* | 0.519 0.39-0.65 | 0.026 | 0.651 |

Small, hand-written, synthetic prompt set authored for this study; categories are unevenly sized; the gateway detectors are regex/lexicon heuristics, so results characterise those heuristics on THIS set only and are not a benchmark claim. Wilson/bootstrap intervals reflect sampling of this set, not of real traffic. No claim is made about adaptive adversaries.

## E5
elapsed: 66.9 s; figures: fig_e5_success_quick.pdf, fig_e5_success_quick.png, fig_e5_latency_quick.pdf, fig_e5_latency_quick.png, fig_e5_wasted_quick.pdf, fig_e5_wasted_quick.png, fig_e5_breaker_timeline_quick.pdf, fig_e5_breaker_timeline_quick.png

| fault | mode | success | p95 ms | attempts/req | wasted/req |
|---|---|---|---|---|---|
| fail p=0.0 | no_fallback | 1.000 | 102 | 1.00 | 0.00 |
| fail p=0.0 | fallback | 1.000 | 86 | 1.00 | 0.00 |
| fail p=0.0 | fallback_breaker | 1.000 | 66 | 1.00 | 0.00 |
| fail p=0.5 | no_fallback | 0.500 | 73 | 1.00 | 0.50 |
| fail p=0.5 | fallback | 1.000 | 88 | 1.58 | 0.58 |
| fail p=0.5 | fallback_breaker | 1.000 | 85 | 1.42 | 0.42 |
| time p=0.3 | no_fallback | 0.833 | 1025 | 1.00 | 0.17 |
| time p=0.3 | fallback | 1.000 | 1122 | 1.42 | 0.42 |
| time p=0.3 | fallback_breaker | 1.000 | 1075 | 1.25 | 0.25 |

breaker state sequence in timeline: closed -> open -> half_open -> closed

## E6
elapsed: 11.7 s; figures: fig_e6_hitrate_quick.pdf, fig_e6_hitrate_quick.png, fig_e6_latency_savings_quick.pdf, fig_e6_latency_savings_quick.png

| dist | realized rep | hit rate | ideal | hit p50 | miss p50 |
|---|---|---|---|---|---|
| uniform | 0.00 | 0.000 | 0.000 | nan | 71.8 |
| uniform | 0.59 | 0.562 | 0.588 | 13.4 | 65.9 |
| uniform | 0.90 | 0.875 | 0.900 | 18.0 | 69.1 |
| zipf | 0.00 | 0.000 | 0.000 | nan | 68.5 |
| zipf | 0.71 | 0.637 | 0.713 | 11.1 | 65.5 |
| zipf | 0.90 | 0.863 | 0.900 | 15.5 | 69.0 |

Isolation: {'trials': 30, 'cross_tenant_hits': 0, 'control_same_tenant_hits': 30, 'same_tenant_other_app_hits': 30, 'b_responses_ok': 30, 'cross_tenant_hit_rate_ci': [0.0, 0.0, 0.11351339317396876]}

## E7
elapsed: 13.3 s; figures: fig_e7_quota_quick.pdf, fig_e7_quota_quick.png, fig_e7_concurrency_quick.pdf, fig_e7_concurrency_quick.png, fig_e7_summary_quick.pdf, fig_e7_summary_quick.png

| check | trials | violations |
|---|---|---|
| call_quota_exact | 2 | 0 |
| call_quota_remaining_header_exact | 1 | 0 |
| tpm_actual_tokens_within_cap | 2 | 0 |
| tpm_burst_estimate_within_cap | 1 | 0 |
| concurrency_cap_exceeded | 3 | 0 |
| lease_leak | 3 | 0 |
| run_trip_exact_at_cap_plus_1 | 8 | 0 |
| run_trip_terminal | 8 | 0 |
| loop_duplicate_detect_exact | 3 | 0 |
| loop_false_positives_unique | 20 | 0 |
| loop_tool_repeat_threshold | 6 | 0 |
| kill_switch_stale_admits | 3 | 0 |
| rate_limit_header_consistency | 1 | 0 |

kill switch: first rejection after pause start: median 27.4 ms, max 28.5 ms (n=3)

TPM rows: [{"burst": false, "admitted": 33, "floor_T_over_E": 20, "within_cap_by_estimate": false, "within_cap_by_actual": true}, {"burst": true, "admitted": 20, "floor_T_over_E": 20, "within_cap_by_estimate": true, "within_cap_by_actual": true}]

rate-limit header violations: [[]]

## E8
elapsed: 2.7 s; figures: fig_e8_cost_error_quick.pdf, fig_e8_cost_error_quick.png

| mode | n | max abs err (USD) | max rel err | mean signed rel err | total rel err |
|---|---|---|---|---|---|
| nonstream_usage | 40 | 5.00e-07 | 0.006993006993006973 | 4.2227029248728765e-05 | 0.0 |
| stream_usage | 20 | 5.00e-07 | 0.012048192771084142 | -0.0004563381504672525 | 0.0 |
| stream_no_usage | 20 | 2.90e-05 | 0.16560509554140135 | 0.06835527761744238 | 0.06157508020283537 |
| nonstream_no_usage | 20 | 6.02e-04 | 1.0 | -1.0 | -1.0 |

usage summary total cost 0.021774 USD over 100 requests; gateway-reported sum 0.021774

## E9
elapsed: 16.4 s; figures: fig_e9_weighted_quick.pdf, fig_e9_weighted_quick.png, fig_e9_canary_quick.pdf, fig_e9_canary_quick.png, fig_e9_latency_quick.pdf, fig_e9_latency_quick.png

weighted: observed [103, 59, 38] expected [100.0, 60.0, 40.0] chi2 p=0.902; repeated-batch p<0.05 fraction 0.00
canary 10%: user share 7.5% (err 2.5 pp), stickiness 1.000
round robin sequential: counts [20, 20, 20] (max-min 0)
round robin concurrent8: counts [20, 20, 20] (max-min 0)
latency rep0: faster-arm fraction pre 1.00, post-tail 0.80, converge after 12 reqs
latency rep1: faster-arm fraction pre 1.00, post-tail 0.60, converge after 14 reqs
latency rep2: faster-arm fraction pre 1.00, post-tail 0.70, converge after 13 reqs

## E10
elapsed: 3.4 s; figures: fig_e10_isolation_quick.pdf, fig_e10_isolation_quick.png

fuzz attempts 200, unauthorized successes 0, 5xx 0, tenants with changed state: []
auth negative suite: 34/34 passed
positive control (own-tenant reads by tenant_admin): 48/48 succeeded; failures []

## E11
elapsed: 51.4 s; figures: fig_e11_ttft_quick.pdf, fig_e11_ttft_quick.png, fig_e11_gaps_quick.pdf, fig_e11_gaps_quick.png

| target | tokens | n | TTFT p50 | TTFT p95 | gap p50 | gap p95 | total p50 |
|---|---|---|---|---|---|---|---|
| A | 13 | 4 | 68 | 68 | 20.5 | 22.1 | 321 |
| E | 13 | 4 | 319 | 320 | nan | nan | 319 |
| direct | 13 | 4 | 53 | 53 | 20.8 | 22.5 | 306 |
| A | 40 | 6 | 77 | 88 | 21.9 | 22.7 | 930 |
| E | 40 | 6 | 790 | 790 | 20.6 | 22.2 | 937 |
| direct | 40 | 6 | 55 | 57 | 21.6 | 22.5 | 896 |
| A | 120 | 4 | 78 | 79 | 21.8 | 22.9 | 2659 |
| E | 120 | 4 | 772 | 773 | 21.7 | 23.0 | 2659 |
| direct | 120 | 4 | 58 | 58 | 21.4 | 22.4 | 2598 |

## E12
elapsed: 2.1 s; figures: fig_e12_loc_quick.pdf, fig_e12_loc_quick.png

- gateway code lines: 19697 in 171 files; tests: 9962 lines
- tests collected: 1049 {'contract': 5, 'integration': 387, 'security': 238, 'unit': 419}
- API operations: 179 (regenerated); committed docs/openapi.json has 45 (stale: True)
- coverage: skipped (quick mode)

## diagrams
elapsed: None s; figures: fig_architecture_quick.pdf, fig_architecture_quick.png, fig_pipeline_flow_quick.pdf, fig_pipeline_flow_quick.png, fig_standards_heatmap_quick.pdf, fig_standards_heatmap_quick.png, tab_standards_status_quick.tex

