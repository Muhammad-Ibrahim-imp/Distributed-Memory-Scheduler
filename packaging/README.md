# MARS for Windows

MARS stands for Memory-Aware Resource Scheduler.

Install `MARS-Setup.exe` on each 64-bit Windows PC on the private LAN.
Open **MARS** from Start. The installer adds private-profile, local-subnet
firewall rules for TCP 8443 (coordinator) and 8444 (worker pairing).

1. Choose **Worker node** on each remote computer and leave it listening.
2. Choose **Coordinator** on the computer with the matrices. Enter the remote
   worker IPv4 addresses. MARS detects the coordinator address and selects
   a shared RAM cap. Leave the list blank for a local-only job.
3. Compare the pairing codes on both terminals over a trusted channel. Approve
   on both sides only when the codes match and the request is expected. Each
   worker generates its own private key. MARS handles certificate enrollment.
4. After the authenticated worker count appears, enter both float64 NPY paths.
   MARS reads and displays their dimensions, selects a tile size and suggests
   an output path. Confirm multiplication.

See `docs/MARS_TUI_CONNECTION.md` in the source repository for troubleshooting
and source-based setup.

MARS always uses optimized worker compute with direct local reads. Choosing
one worker runs that same path on the coordinator. Choosing more workers
requires all of them to join before computation starts.

MARS validates the entered tile size against its memory and transfer limits.
Smaller matrices and edge tiles use their actual dimensions. MARS fills the
largest in-flight task window that the worker slots, task count, and memory
budget allow. Workers take new products as slots free up. The coordinator accumulates
products into its output file and frees each distributed product immediately.
The minimum cap is 512 MiB per computer. For two 10,000 × 10,000 float64
matrices with two selected workers, 1,536 MiB each sets a combined 3 GiB cap.
Windows enforces the cap on both committed memory and resident pages in the
dedicated matrix session, including the coordinator's worker. The OS file
cache is managed separately.

## Building the installer

Use 64-bit Python 3.12 to 3.14 and Inno Setup 6. Install the dependencies for
the Windows matrix launcher in your build environment:

```powershell
python -m pip install pyinstaller pywin32 cryptography PyYAML opencv-python-headless numpy psutil protobuf
python scripts/windows_matrix_app.py
.\packaging\build-windows.ps1
```

The second command opens the TUI from source. The build script creates and
checks `dist/MARS/MARS.exe`, then compiles `dist/MARS-Setup.exe`. Use
`-Python` and `-Iscc` to supply full paths when those tools are outside PATH.
Use `-OutputDirectory` to build into a separate folder while another MARS
executable is running.
