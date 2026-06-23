import os
import asyncio
import json
import struct

class FileTransfer:
    def __init__(self, hostname: str, download_dir: str = "downloads",
                 on_connect_cb=None, on_disconnect_cb=None,
                 on_file_received_cb=None, on_progress_cb=None,
                 on_chat_msg_cb=None):
        self.hostname = hostname
        self.download_dir = download_dir
        self.on_connect_cb = on_connect_cb
        self.on_disconnect_cb = on_disconnect_cb
        self.on_file_received_cb = on_file_received_cb
        self.on_progress_cb = on_progress_cb
        self.on_chat_msg_cb = on_chat_msg_cb

        self.reader = None
        self.writer = None
        self.connected_peer_name = None
        self._connection_task = None
        self._response_future = None
        self.server = None

        # Check if download_dir exists
        if not os.path.exists(self.download_dir):
            os.makedirs(self.download_dir)

    async def send_chat_message(self, message: str) -> bool:
        """Sends a simple chat text message to the connected peer."""
        if not self.writer or not self.reader:
            raise ConnectionError("Not connected to peer")
        await send_frame(self.writer, {
            "type": "CHAT_MSG",
            "sender": self.hostname,
            "message": message
        })
        return True

    async def connect(self, peer_ip: str, peer_port: int) -> bool:
        """Connect to a remote peer and perform handshake."""
        if self.writer is not None:
            # Already connected
            return False

        try:
            reader, writer = await asyncio.open_connection(peer_ip, peer_port)

            # Start background reader task for this connection
            self._connection_task = asyncio.create_task(
                self._handle_connection(reader, writer, is_server=False)
            )

            # Prepare to wait for CONNECT_RESP
            self._response_future = asyncio.get_running_loop().create_future()

            # Send connection request
            await send_frame(writer, {"type": "CONNECT_REQ", "hostname": self.hostname})

            try:
                # Wait up to 5 seconds for the response
                resp_header, _ = await asyncio.wait_for(self._response_future, timeout=5.0)
                if resp_header.get("type") == "CONNECT_RESP" and resp_header.get("status") == "accepted":
                    self.connected_peer_name = resp_header.get("hostname", "Unknown")
                    if self.on_connect_cb:
                        self.on_connect_cb(self.connected_peer_name)
                    return True
                else:
                    writer.close()
                    try:
                        await writer.wait_closed()
                    except Exception:
                        pass
                    return False
            except asyncio.TimeoutError:
                writer.close()
                try:
                    await writer.wait_closed()
                except Exception:
                    pass
                return False

        except Exception as e:
            print(f"Connection Failed: {e}")
            return False

    async def send_file(self, filepath: str, progress_callback=None) -> bool:
        """Send a local file to the connected peer in 64KB chunks."""
        if not self.writer or not self.reader:
            raise ConnectionError("Not connected to peer")

        filename = os.path.basename(filepath)
        filesize = os.path.getsize(filepath)

        # Prepare to wait for SEND_FILE_RESP
        self._response_future = asyncio.get_running_loop().create_future()

        # Send request to transfer file
        await send_frame(self.writer, {
            "type": "SEND_FILE_REQ",
            "filename": filename,
            "size": filesize
        })

        # Wait for receiver to accept
        try:
            resp_header, _ = await asyncio.wait_for(self._response_future, timeout=5.0)
            if resp_header.get("type") != "SEND_FILE_RESP" or resp_header.get("status") != "accepted":
                print("File transfer rejected by remote peer")
                return False
        except asyncio.TimeoutError:
            print("Timeout waiting for file transfer response")
            return False

        chunk_size = 64 * 1024
        bytes_sent = 0

        with open(filepath, "rb") as f:
            while bytes_sent < filesize:
                chunk = f.read(chunk_size)
                if not chunk:
                    break

                # Send chunk
                await send_frame(self.writer, {
                    "type": "FILE_CHUNK",
                    "payload_size": len(chunk)
                }, payload=chunk)

                bytes_sent += len(chunk)

                # Trigger progress updates
                if progress_callback:
                    progress_callback(bytes_sent, filesize)
                if self.on_progress_cb:
                    self.on_progress_cb(bytes_sent, filesize, is_sending=True)

        await send_frame(self.writer, {"type": "TRANSFER_COMPLETE"})
        return True

    async def handle_receive_file(self, req_header: dict, progress_callback=None) -> bool:
        """Receives a file from the connected peer and writes it to disk."""
        if not self.writer or not self.reader:
            raise ConnectionError("Not connected to peer")

        filename = req_header.get("filename")
        filesize = req_header.get("size")
        if not filename or filesize is None:
            return False

        # Accept the transfer request by sending SEND_FILE_RESP
        await send_frame(self.writer, {"type": "SEND_FILE_RESP", "status": "accepted"})

        # Build output file path in downloads folder
        filepath = os.path.join(self.download_dir, filename)
        bytes_received = 0

        try:
            with open(filepath, "wb") as f:
                while bytes_received < filesize:
                    header, payload = await read_frame(self.reader)

                    if header.get("type") == "FILE_CHUNK":
                        f.write(payload)
                        bytes_received += len(payload)

                        if progress_callback:
                            progress_callback(bytes_received, filesize)
                        if self.on_progress_cb:
                            self.on_progress_cb(bytes_received, filesize, is_sending=False)

                    elif header.get("type") == "TRANSFER_COMPLETE":
                        break
                    else:
                        print(f"Unexpected frame during transfer: {header.get('type')}")
                        return False

            return bytes_received == filesize
        except Exception as e:
            print(f"Error receiving file: {e}")
            return False

    async def start_server(self, host: str = "0.0.0.0", port: int = 6000):
        """Starts the TCP socket server to listen for incoming transfer connections."""
        self.server = await asyncio.start_server(
            self._accept_client,
            host,
            port
        )
        print(f"TCP server listening on {host}:{port}")
        # Keep serving in the background
        async with self.server:
            await self.server.serve_forever()

    async def _accept_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        """Accepts a connection from client if we're not busy."""
        if self.writer is not None:
            # Already connected to a peer, reject the new client
            try:
                await send_frame(writer, {"type": "CONNECT_RESP", "status": "rejected", "reason": "busy"})
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass
            return

        # Start the background task to manage this connection
        self._connection_task = asyncio.create_task(
            self._handle_connection(reader, writer, is_server=True)
        )

    async def _handle_connection(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, is_server: bool):
        """Handles reading from connection socket in the background."""
        self.reader = reader
        self.writer = writer

        try:
            # 1. Server Handshake
            if is_server:
                header, _ = await read_frame(self.reader)
                if header.get("type") == "CONNECT_REQ":
                    self.connected_peer_name = header.get("hostname", "Unknown")
                    await send_frame(self.writer, {
                        "type": "CONNECT_RESP",
                        "status": "accepted",
                        "hostname": self.hostname
                    })
                    if self.on_connect_cb:
                        self.on_connect_cb(self.connected_peer_name)
                else:
                    await send_frame(self.writer, {"type": "CONNECT_RESP", "status": "rejected"})
                    writer.close()
                    await writer.wait_closed()
                    return

            # 2. Main message reading loop
            while True:
                header, payload = await read_frame(self.reader)

                # Route response messages to future
                if header.get("type") in ("CONNECT_RESP", "SEND_FILE_RESP"):
                    if self._response_future and not self._response_future.done():
                        self._response_future.set_result((header, payload))
                    continue

                # Handle incoming file transfer request
                if header.get("type") == "SEND_FILE_REQ":
                    filename = header.get("filename")
                    success = await self.handle_receive_file(header)
                    if success and self.on_file_received_cb:
                        self.on_file_received_cb(filename)
                elif header.get("type") == "CHAT_MSG":
                    sender = header.get("sender", "Peer")
                    msg = header.get("message", "")
                    if self.on_chat_msg_cb:
                        self.on_chat_msg_cb(sender, msg)
                else:
                    # Connection closed or unknown frame type
                    break

        except asyncio.IncompleteReadError:
            # Clean disconnect
            pass
        except Exception as e:
            print(f"Session error: {e}")
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

            self.reader = None
            self.writer = None
            self.connected_peer_name = None

            if self.on_disconnect_cb:
                self.on_disconnect_cb()

async def send_frame(writer: asyncio.StreamWriter, header: dict, payload: bytes = b""):
    """Sends a frame over the socket."""
    # 1. header dict -> JSON string -> encode to UTF-8 Bytes
    header_bytes = json.dumps(header).encode('utf-8')
    header_len = len(header_bytes)

    # 2. pack header into 4 Bytes format (Big-Endian integer)
    length_prefix = struct.pack('!I', header_len)

    # 3. write length prefix, JSON header, and binary payload to stream
    writer.write(length_prefix)
    writer.write(header_bytes)
    if payload:
        writer.write(payload)

    await writer.drain()

async def read_frame(reader: asyncio.StreamReader) -> tuple[dict, bytes]:
    """Reads a single frame from the socket."""
    # Read the 4-byte header length
    length_prefix = await reader.readexactly(4)
    header_len = struct.unpack('!I', length_prefix)[0]

    # Read the JSON header
    header_bytes = await reader.readexactly(header_len)
    header = json.loads(header_bytes.decode('utf-8'))

    # Read binary payload if exists
    payload_size = header.get("payload_size", 0)
    payload = b""

    if payload_size > 0:
        payload = await reader.readexactly(payload_size)

    return header, payload

if __name__ == "__main__":
    import sys

    async def run_test():
        def on_connect(peer):
            print(f"Connection established with {peer}")
        def on_disconnect():
            print("Disconnected from peer")
        def on_file_received(filename):
            print(f"File received successfully: {filename}")
        def on_progress(bytes_action, bytes_total, is_sending):
            pct = (bytes_action / bytes_total) * 100
            action = "Sending" if is_sending else "Receiving"
            print(f"{action}: {bytes_action}/{bytes_total} bytes ({pct:.1f}%)", end="\r")

        ft = FileTransfer(
            hostname="TestDevice",
            on_connect_cb=on_connect,
            on_disconnect_cb=on_disconnect,
            on_file_received_cb=on_file_received,
            on_progress_cb=on_progress
        )

        if len(sys.argv) > 1 and sys.argv[1] == "listen":
            print("Starting File Transfer Server on port 6000...")
            await ft.start_server(host="127.0.0.1", port=6000)

        elif len(sys.argv) > 2 and sys.argv[1] == "send":
            filepath = sys.argv[2]
            if not os.path.exists(filepath):
                print(f"Error: File '{filepath}' does not exist.")
                return

            print(f"Connecting to server and sending '{filepath}'...")
            connected = await ft.connect("127.0.0.1", 6000)

            if connected:
                print("Connected! Starting transfer...")
                success = await ft.send_file(filepath)
                print()

                if success:
                    print("File sent successfully!")
                else:
                    print("File transfer failed.")
            else:
                print("Could not connect to server.")
        else:
            print("Usage:")
            print("  python3 transfer.py listen")
            print("  python3 transfer.py send <filepath>")

    try:
        asyncio.run(run_test())
    except KeyboardInterrupt:
        print("\nExiting...")
