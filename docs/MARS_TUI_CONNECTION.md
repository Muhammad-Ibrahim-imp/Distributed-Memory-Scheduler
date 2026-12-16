# MARS Windows TUI connections

Install the same MARS build on each computer on a trusted private LAN. The
installer creates private-profile, local-subnet firewall rules for coordinator
TCP 8443 and worker pairing TCP 8444. If running from source, configure these
rules for the Python executable yourself. Allow only the intended LAN.

## Run a job

1. Open MARS on each remote computer, choose **Worker node**, and leave it
   listening.
2. On the computer with the matrices, choose **Coordinator**. Enter the remote
   worker IPv4 addresses separated by commas. MARS detects the coordinator's
   LAN address and chooses a shared RAM cap. Leave the worker list blank for a
   local-only job.
3. Each worker sees the coordinator's source IP, requested RAM limit and a
   pairing code. Compare the code with the coordinator terminal over a trusted
   channel. Press **Y** on the worker if it matches and the request is expected.
   Press **N** to decline. The coordinator must also confirm the matching code.
   Never approve a mismatch or an unexpected request.
4. MARS enrolls each approved worker and waits for authenticated worker
   heartbeats. The coordinator displays the connected count, including its
   local worker.
5. Enter the paths to the two nonempty, two-dimensional float64 NPY files.
   MARS displays their dimensions and checks multiplication compatibility.
   MARS selects a tile size and suggests a new output NPY path. Confirm the job.

The minimum RAM cap is 512 MiB per computer. Every computer must have enough
available memory for the selected cap. MARS uses Windows Job Objects and
working-set limits for the matrix session.

The default cap is up to 1,536 MiB, based on available coordinator memory.
Set `MARS_RAM_MIB` in the environment before launching MARS to choose a
different shared cap. Set `MARS_TILE_SIZE` to override automatic tiling.
If a worker has insufficient available memory, restart the coordinator with
a lower cap and pair again.

## Security and troubleshooting

The initial pairing connection uses an ephemeral TLS certificate and a code
derived from the TLS handshake. Comparing the code on both terminals over a
trusted channel authenticates this bootstrap connection. The coordinator signs
the worker's certificate request after confirmation. The worker generates and
keeps its private key locally. The CA private key is never sent to workers.
The role enrollment secret is sent through the confirmed encrypted connection.
Runtime connections still require project-CA mutual TLS, coordinator hostname
verification, enrollment-secret checks and certificate fingerprint binding.
Session tokens and the existing security pipeline remain in use.

If pairing fails, check that the worker is waiting, the IP is correct, and
TCP 8444 is reachable. If enrollment succeeds but the worker does not join,
check TCP 8443 on the coordinator and the terminals for errors. Check that
the computers' clocks agree. The coordinator discards the session's temporary
credentials when it exits normally. After an interrupted run, remove any
leftover `dsm-matrix-*` temporary directories containing credentials using
the appropriate local account.
