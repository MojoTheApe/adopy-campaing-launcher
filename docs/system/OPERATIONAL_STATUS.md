# Investigating Unknown in the Web Home account map

On Home, expand the country and, when shown, the affected team and buyer. **Checked Hub** marks the latest successful scope check. Read the status detail for the current assignment. **Observed** is the last complete observation. **Last check** is a distinct attempt time when supplied. Both use browser local time. Neither is the date of the analytics period.

To count causes, inspect the existing operational feed response in the browser. Group visible accounts with status `unknown` by `status_reason`. Share only aggregate counts. Do not export the response, headers or identifiers.

| Reason | Interpretation |
| --- | --- |
| state_unavailable | The Web gateway could not use the Hub state response. Check the existing service health information. |
| no_unique_match | No single usable observation matched the current assignment. Confirm that inventory and state refer to the same assignment revision. |
| no_confirmation | Hub has no complete observation for this assignment. A missing confirmation alone says nothing about Meta account health. |
| partial or failed | The latest attempt was incomplete or failed. An older confirmation may still be visible. |
| stale | Hub marked the existing confirmation stale. Check the observed time. |
| unresolved | Hub returned Unknown despite a confirmation. The available fields do not establish why. |

The feed uses the existing scoped state and inventory reads. No additional check against Meta is needed to display these details.
