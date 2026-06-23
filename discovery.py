import socket
import threading
import time

UDP_PORT = 5001

def get_local_ip() -> str:
    '''find local ip addr of machine'''
    s = socket.socket(socket.AF_INET,socket.SOCK_DGRAM)

    try:
        s.connect(("8.8.8.8",80))
        ip = s.getsockname()[0]
    except Exception:
        ip = "127.0.0.1"
    finally:
        s.close()
    return ip

class DeviceDiscovery:
    #constructor
    def __init__(self,hostname: str,tcp_port: int):
        self.hostname = hostname
        self.tcp_port = tcp_port
        self.running_listener = False
        self.listener_sock = None

    #start listening
    def start_listener(self):
        self.running_listener = True
        thread = threading.Thread(target=self._listener_loop, daemon=True)
        thread.start()

    def stop_listener(self):
        self.running_listener = False
        if self.listener_sock:
            try:
                self.listener_sock.close()
            except Exception:
                pass
            self.listener_sock = None

    def _listener_loop(self):
        #create UDP packet
        sock = socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
        self.listener_sock = sock
        
        # Allow multiple instances on the same machine to bind to the same UDP port
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        except AttributeError:
            pass

        #bind to all network interfaces on part 5001
        sock.bind(("",UDP_PORT))


        while self.running_listener:
            try:
                #recvfrom blocks until a UDP packet arrives
                data,addr = sock.recvfrom(1024)
                #decode message
                message = data.decode("utf-8")

                if message.startswith("QSHARE_PING:"):
                    #Example message format: "QSHARE_PING:SenderHostName:TCPPort"
                    parts = message.split(":")
                    if len(parts) >= 3:
                        sender_name = parts[1]
                        sender_port = parts[2]

                        #construct pong message
                        pong_msg = f"QSHARE_PONG:{self.hostname}:{self.tcp_port}"

                        #send  response
                        sock.sendto(pong_msg.encode("utf-8"),addr)
            except Exception as e:
                print(f"Lister error : {e}")
                break
        sock.close()

        pass

    def scan(self, timeout: float = 2.0) -> list[dict]:
        discovered_devices = []

        #create UDP socket
        sock = socket.socket(socket.AF_INET,socket.SOCK_DGRAM)

        #enable broadcast
        sock.setsockopt(socket.SOL_SOCKET,socket.SO_BROADCAST,1)

        #set timeout
        sock.settimeout(timeout)

        # Format: QSHARE_PING:HostDeviceName:TCPPort
        ping_msg = f"QSHARE_PING:{self.hostname}:{self.tcp_port}"
        
        # Send broadcast to port 5001
        sock.sendto(ping_msg.encode("utf-8"), ("255.255.255.255", UDP_PORT))
        
        start_time = time.time()
        while time.time() - start_time < timeout:
            try:
                # Block and wait for a response
                data, addr = sock.recvfrom(1024)
                message = data.decode("utf-8")
                
                # Check if this is a response from another qshare instance
                if message.startswith("QSHARE_PONG:"):
                    # Message format: QSHARE_PONG:DeviceName:TCPPort
                    parts = message.split(":")
                    if len(parts) >= 3:
                        remote_name = parts[1]
                        remote_port = int(parts[2])
                        
                        device_info = {
                            "ip": addr[0],
                            "name": remote_name,
                            "port": remote_port
                        }
                        
                        # Avoid adding the same device twice
                        if device_info not in discovered_devices:
                            discovered_devices.append(device_info)

            except socket.timeout:
                # This is a normal event! It means no more devices responded in time.
                break
            except Exception as e:
                print(f"Scan error: {e}")
                break
                
        # Clean up and return
        sock.close()
        return discovered_devices






if __name__ == "__main__":
    import sys

    my_name = socket.gethostname()


    my_ip = get_local_ip()
    print(f"MY IP : {my_ip}, Hostname : {my_name}")

    discovery = DeviceDiscovery(my_name,6000)
    if(len(sys.argv) > 1 and sys.argv[1] == "listen"):
        print("started listening...\nPress Cntrl+C to stop it.")
        discovery.start_listener()
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            print("stoppingg.....")
    else:
        print("Scanning for 2 seconds ...")
        devices = discovery.scan()
        print(f"Discovered : {devices}")


