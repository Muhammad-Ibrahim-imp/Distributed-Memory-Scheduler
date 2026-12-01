
import numpy as np

folder = "results/distributed-work"

A = np.load(f"{folder}/a-512-0.npy")
B = np.load(f"{folder}/b-512-0.npy")
C = np.load(f"{folder}/c-512-0.npy")

np.set_printoptions(
    precision=3,
    suppress=True
)

print("Matrix A:")
print(A[:5, :5])

print("\nMatrix B:")
print(B[:5, :5])

print("\nDistributed result C:")
print(C[:5, :5])

expected = A @ B

print("\nNative NumPy result:")
print(expected[:5, :5])

np.testing.assert_allclose(
    C,
    expected,
    rtol=2e-4,
    atol=2e-4
)

print("\nFull matrix correctness: PASSED")

np.savetxt(
    "results/matrix_result.csv",
    C,
    delimiter=","
)
