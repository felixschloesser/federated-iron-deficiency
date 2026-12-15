"""Run the hospital's lab-order endpoint (web/shared/grpc/messages.proto) until stopped."""

from web.hospital.lab.grpc_server import serve
from web.shared.grpc.command import GrpcRunServer


class Command(GrpcRunServer):
    help = __doc__
    serve = staticmethod(serve)
    endpoint_name = "Lab-order endpoint"
    example_address = "127.0.0.1:8443"
