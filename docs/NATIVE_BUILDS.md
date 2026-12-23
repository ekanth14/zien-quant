# Building the C++ and OCaml parts

Both are optional. Without them ZILLERS still works: Python does the simulations, and Rust's risk decision stands alone.

## C++ simulations

[`native/quant_kernels.cpp`](../native/quant_kernels.cpp) runs the heavy loops, such as permutation tests, Monte Carlo and GARCH. It gives
exactly the same numbers as the Python version, and [the tests](../india_terminal/test_native_kernels.py) check that.

```powershell
work\india-venv\Scripts\python.exe scripts\build_native.py
```

It uses the MSVC Build Tools on Windows, and g++ or clang++ elsewhere. If Windows blocks the file, ZILLERS falls back to Python. Set
`ZIEN_NATIVE=0` to force that.

## OCaml risk check

[`ocaml/risk_gate/risk_gate.ml`](../ocaml/risk_gate/risk_gate.ml) is a second, separate risk check. When Rust has approved and sized a paper
order, OCaml tests the limits again before anything is saved. It can refuse the order, but never approve one or change its size. The
journal notes *agree*, *blocked* or *unavailable* with each decision.

Windows Smart App Control blocks the OCaml tools for Windows, so build it in WSL. Run these from the project folder:

```powershell
wsl -d Ubuntu -u root -- apt-get install -y ocaml
```

```powershell
wsl -d Ubuntu --cd ocaml/risk_gate -- ocamlopt -o risk_gate risk_gate.ml
```

ZILLERS finds the result and runs it through WSL, which takes about 0.1 seconds for each order. Set `ZIEN_WSL_DISTRO` if your Linux isn't
called Ubuntu. On Linux or a Mac, run the `ocamlopt` part in `ocaml/risk_gate`.
