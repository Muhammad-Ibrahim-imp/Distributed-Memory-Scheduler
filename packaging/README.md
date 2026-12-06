# MARS for Windows

MARS stands for Memory-Aware Resource Scheduler.

Install `MARS-Setup.exe` on each 64-bit Windows PC on the private LAN.
Open **MARS** from Start. The installer adds a Windows
Firewall rule for TCP 8443 on private networks for traffic from the local subnet.

Press Enter to submit an answer, then type B and press Enter to go back or
type Q and press Enter to cancel setup. The terminal uses the MARS web palette
when ANSI color is available. A lime cursor requires terminal support for
cursor color changes. Set NO_COLOR for plain output. On narrow windows, the
wordmark collapses to a text heading.

1. Choose **Coordinator** on the computer that owns the matrices. Enter the
   total number of workers, including that computer, and the same RAM limit in
   MiB for each worker. Enter both matrix shapes, the two float64 NPY paths,
   and a tile size in elements, such as 512 for 512 × 512 tiles.
   Choose a new output NPY path and enter the coordinator's
   LAN IPv4 address for a multi-node job.
2. Send each remote operator their printed node ID, RAM limit, enrollment
   secret, private key, node certificate, and CA certificate, plus the
   coordinator address. Share each private key directly with its intended
   operator. Include the full BEGIN and END lines of each PEM.
3. On every remote computer, choose **Node** and enter those values. The
   coordinator waits for the selected number of workers before launching the
   multiplication. The float64 result appears at the output path on the
   coordinator.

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
