"""The base of each party's `grpcrunserver` command: run that party's gRPC
endpoint until stopped. Django finds commands per app, so each party keeps a
small command file that names its endpoint."""

from collections.abc import Callable
from typing import Any

import grpc
from django.core.management.base import BaseCommand, CommandParser


class GrpcRunServer(BaseCommand):
    """Serve one endpoint; a party's command sets the three class attributes."""

    serve: Callable[[str], tuple[grpc.Server, int]]
    endpoint_name: str
    example_address: str

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "address", help=f"host:port, for example {self.example_address}"
        )

    def handle(self, *args: Any, **options: Any) -> None:
        server, _ = self.serve(options["address"])
        self.stdout.write(f"{self.endpoint_name} on {options['address']}")
        # The demo redirects stdout to a file, which would buffer this line until
        # exit.
        self.stdout.flush()
        server.wait_for_termination()
