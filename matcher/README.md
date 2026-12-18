# matcher/ (Rust, Stage 2)

The fast map matcher, written in Rust and called from Python through PyO3.

**Not started yet.** The Python HMM matcher (`pipeline/matching.py`: `StreetGraph`,
`HMMMatcher`, `viterbi`) is done and tested in `tests/test_hmm.py`. Port it here.

Plan:

1. `cargo new --lib ripple_matcher`, then add `pyo3` and `maturin` (`pip install maturin`, `maturin develop`).
2. Expose one function: `match_points(lat: Vec<f64>, lon: Vec<f64>, ts: Vec<f64>, ...) -> Vec<(edge_id, along_m)>`.
3. Check that it gives the same answers as the Python version on the committed sample. That comparison is a test.
4. Measure points per second. The pure-Python route-projection matcher does about **5,000–13,000 points/s** on the sample (see `pipeline.build` output), and that's the number to beat.

Install Rust with `curl https://sh.rustup.rs -sSf | sh`. It isn't on this machine yet.
