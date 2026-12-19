# Profile ownership and handoff (ACL-3375)

The Hub owns one state record per canonical physical Multilogin profile UUID. The current named account assignment is independently validated for every request. An immutable assignment change never allows a new owner to inherit a previous profile grant.

A grant includes its owner and epoch. One managed execution operation captures an epoch and checks it again before dispatching a profile start or a Graph operation. A transfer first moves the current owner to a closing state and changes the epoch. Only the trusted coordinator can acknowledge actual closure and grant the recipient a new epoch. The same-machine profile lease and slot queue remain required so the closing transition cannot race an active execution operation. An expired grant is unavailable. A timeout, failure to contact the coordinator, or lost response is not evidence of closure.

## Controlled staging enablement

The new Hub schema and route must be deployed to the authorized staging environment before enabling coordination in its execution server. Configure the Hub-side coordinator capability and the corresponding trusted server-side capability using the existing secret handling workflow. The process configuration is `ACL_PROFILE_COORDINATION=1`, `ACL_PROFILE_SERVER_ID` for the stable execution owner, and `ACL_PROFILE_COORDINATOR_KEY` matching the Hub secret `PROFILE_COORDINATOR_KEY`. The server must be isolated from production during test. Do not distribute the coordinator capability to user browsers or buyer devices.

The legacy Web application keeps its reviewed authorization behavior until this mode is explicitly enabled. Its older unscoped buyer-hold actions remain unavailable. When central coordination is enabled, missing configuration, missing permission, Hub failure, stale epochs and uncertain closure refuse new operations. Existing expired ACL-3173 holds remain blocking and require reconciliation.

ACL-3376 owns the authenticated buyer device bridge. A managed server-to-device handoff must invoke the backend take-over with the authenticated selected device identity, keep the physical profile locked through slot and stop proof, and carry the resulting epoch. The buyer device must fence every profile dispatch, stop and lock its local profile, then confirm closure through the trusted bridge. Only a current central server receipt permits the same-host hold to be cleared. A duplicate or lost mutation response requires reading the current state rather than starting the profile again. Return or recovery must never infer closure from lease expiry.

## Recovery and limits

A crashed or disconnected owner remains unavailable until its old operations are fenced and closure on that device is independently confirmed. The execution coordinator cannot establish a remote device stop using only its own launcher's status. Do not infer remote closure from a browser click, a missing local process, or a timeout. If the previous device cannot be reached, keep the central record and local hold blocked until an authorized operator reconciles actual provider and device state. Ownership changes and renewals are audited with the actor, physical profile, epoch, and transition.

Fencing applies to ACM-managed operations. An external manual opening in Multilogin that bypasses ACM does not present an epoch, so ACM cannot prevent it or prove its remote closure. Test with isolated profiles and use the managed device path. Multi-server node routing, TLS, and cross-node propagation of old local holds remain separate tasks.
