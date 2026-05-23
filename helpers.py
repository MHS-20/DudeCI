"""
helpers.py

Shared communication utility used by all CI system components.
Sends a message over a TCP socket and returns the response.
"""

import socket


def communicate(host, port, request):
    """
    Open a TCP connection to host:port, send request, and return the response.

    Args:
        host (str): Target hostname or IP address.
        port (int): Target port number.
        request (str): Message string to send.

    Returns:
        str: Response string from the remote process.

    Raises:
        socket.error: If the connection or communication fails.
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.connect((host, port))
    s.sendall(request.encode("utf-8"))
    response = s.recv(1024).decode("utf-8")
    s.close()
    return response
