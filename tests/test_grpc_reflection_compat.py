"""grpcio must satisfy the generated code that grpcio-reflection ships.

grpcio-reflection 1.86.1 refuses to import on grpcio 1.86.0, and serve()
imports it at startup, so docling-serve-grpc exited before it was ready.
"""

from importlib.metadata import version

from packaging.version import Version


def test_grpc_reflection_imports_with_installed_grpcio() -> None:
    from grpc_reflection.v1alpha import reflection

    assert reflection.SERVICE_NAME == "grpc.reflection.v1alpha.ServerReflection"


def test_grpcio_is_not_older_than_grpcio_reflection() -> None:
    grpcio = Version(version("grpcio"))
    reflection = Version(version("grpcio-reflection"))
    assert grpcio >= reflection, f"grpcio {grpcio} < grpcio-reflection {reflection}"
