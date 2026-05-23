import socket

BUFFER_SIZE = 1024


def send_message(host, port, message):
    conn = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    conn.connect((host, port))
    conn.sendall(message.encode("utf-8"))
    reply = conn.recv(BUFFER_SIZE).decode("utf-8")
    conn.close()
    return reply
