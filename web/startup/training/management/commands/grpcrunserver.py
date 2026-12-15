"""Run the startup's screening-models gRPC endpoint until stopped.

See features/startup/release.feature."""

from web.shared.grpc.command import GrpcRunServer
from web.startup.training.grpc_server import serve


class Command(GrpcRunServer):
    help = __doc__
    serve = staticmethod(serve)
    endpoint_name = "Screening-models endpoint"
    example_address = "127.0.0.1:8442"
