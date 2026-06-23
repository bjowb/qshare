import asyncio
import os
import socket
import pyperclip
import subprocess
import time
from textual.app import App, ComposeResult
from textual.containers import Container, Horizontal
from textual.widgets import Header, Footer, Button, Static, Input, RichLog, ProgressBar, TabbedContent, TabPane, ListView, ListItem

from discovery import DeviceDiscovery, get_local_ip
from transfer import FileTransfer

def get_clipboard_image() -> bytes | None:
    """Retrieve raw image bytes from Linux system clipboard via wl-paste or xclip."""
    # 1. Try Wayland clipboard (wl-paste)
    try:
        res = subprocess.run(["wl-paste", "-t", "image/png"], capture_output=True, timeout=1)
        if res.returncode == 0 and len(res.stdout) > 0:
            return res.stdout
    except Exception:
        pass

    # 2. Try X11 clipboard (xclip)
    try:
        res = subprocess.run(["xclip", "-selection", "clipboard", "-t", "image/png", "-o"], capture_output=True, timeout=1)
        if res.returncode == 0 and len(res.stdout) > 0:
            return res.stdout
    except Exception:
        pass

    return None

class QShareApp(App):
    # Keyboard bindings that appear automatically in the footer
    BINDINGS = [
        ("s", "scan", "Scan Network"),
        ("d", "discoverable", "Make Discoverable"),
        ("c", "connect", "Connect to Selected"),
        ("v", "send_clipboard", "Send Clipboard (V)"),
        ("t", "toggle_tab", "Switch Tab"),
    ]

    # Compact CSS layout to ensure everything fits on small terminal screens
    CSS = """
    Screen {
        background: #121214;
    }
    #main-container {
        padding: 0 2;
    }
    Button {
        margin: 0 1;
        background: #34495e;
        color: white;
        height: 3;
    }
    Button:hover {
        background: #1abc9c;
    }
    .status-bar {
        background: #1e1e24;
        color: #f1c40f;
        padding: 0 1;
        text-align: center;
        border: solid #34495e;
        height: 3;
        margin-bottom: 1;
    }
    Input {
        border: tall #34495e;
        background: #1e1e24;
        color: white;
        height: 3;
    }
    ListView {
        height: 6;
        background: #1a1a1e;
        border: solid #34495e;
        margin: 0 0 1 0;
    }
    RichLog {
        background: #1a1a1e;
        border: solid #34495e;
        color: #ecf0f1;
        height: 8;
    }
    Horizontal {
        height: 3;
        margin-bottom: 1;
    }
    #file-input {
        width: 1fr;
    }
    #btn-send {
        width: 12;
        margin: 0;
    }
    #btn-paste {
        width: 24;
        margin: 0 0 0 1;
    }
    """

    def __init__(self, tcp_port: int = 6000):
        super().__init__()
        self.my_name = socket.gethostname()
        self.my_ip = get_local_ip()
        self.tcp_port = tcp_port

        # Make instance of discovery class
        self.discovery = DeviceDiscovery(self.my_name, tcp_port=self.tcp_port)
        
        # Make instance of transfer class with callbacks
        self.transfer = FileTransfer(
            hostname=self.my_name,
            on_connect_cb=self.on_connection_established,
            on_disconnect_cb=self.on_connection_closed,
            on_file_received_cb=self.on_file_received,
            on_progress_cb=self.on_transfer_progress,
            on_chat_msg_cb=self.on_chat_msg_received
        )

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)

        with Container(id="main-container"):
            yield Static(f"Device : [cyan]{self.my_name}[/cyan] | Local IP: [yellow]{self.my_ip}[/yellow]", classes="status-bar", id="status-bar")

            with TabbedContent():
                with TabPane("1. Discovery", id="discovery-tab"):
                    with Horizontal():
                        yield Button("Scan WiFi Network (S)", id="btn-scan", variant="primary")
                        yield Button("Make Discoverable (D)", id="btn-discoverable", variant="success")
                    
                    # Scrollable list for discovered peers
                    yield ListView(id="device-list")
                    yield Button("Connect to Selected Device (C / Enter)", id="btn-connect", variant="warning")
                    
                with TabPane("2. Transfers & Chat", id="transfer-tab"):
                    yield Static("🔴 No Active Connection", id="connection-status")
                    yield ProgressBar(id="progress-bar", show_percentage=True, show_eta=True)
                    
                    with Horizontal():
                        yield Input(placeholder="Enter text message or absolute file path to send...", id="file-input")
                        yield Button("Send", id="btn-send", variant="success")
                        yield Button("Send Clipboard (V)", id="btn-paste", variant="primary")
                        
                    yield RichLog(id="log-screen", max_lines=100)
                    
        yield Footer()

    async def on_mount(self):
        """Called when the application screen is mounted."""
        # 1. Start the UDP discovery listener in the background
        self.discovery.start_listener()
        self.log_message("UDP Discovery listener started.")

        # 2. Start the TCP transfer server in the background
        asyncio.create_task(
            self.transfer.start_server(
                host="0.0.0.0", 
                port=self.tcp_port
            )
        )
        self.log_message(f"TCP Transfer server started on port {self.tcp_port}.")

    def on_unmount(self):
        """Called when the application is shutting down."""
        self.discovery.stop_listener()

    def log_message(self, message):
        """Helper to write to our RichLog widget with rich markup support."""
        log_screen = self.query_one("#log-screen", RichLog)
        if isinstance(message, str):
            from rich.text import Text
            try:
                log_screen.write(Text.from_markup(message))
            except Exception:
                log_screen.write(message)
        else:
            log_screen.write(message)

    # --- Callbacks from FileTransfer ---

    def on_connection_established(self, remote_host: str):
        """Callback triggered when connection handshake completes successfully."""
        self.log_message(f"[green]Successfully connected with: {remote_host}[/green]")
        self.query_one("#connection-status", Static).update(f"🟢 Connected to: [green]{remote_host}[/green]")
        
        # Switch to the transfer tab automatically
        tabbed_content = self.query_one(TabbedContent)
        tabbed_content.active = "transfer-tab"

    def on_connection_closed(self):
        """Callback triggered when peer disconnects."""
        self.log_message("[yellow]Connection lost / disconnected.[/yellow]")
        self.query_one("#connection-status", Static).update("🔴 No Active Connection")

    def on_file_received(self, filename: str):
        """Callback triggered when a file is received."""
        self.log_message(f"[green]Received file: {filename} (saved to downloads/)[/green]")

    def on_transfer_progress(self, bytes_action: int, bytes_total: int, is_sending: bool):
        """Callback triggered to update progress bar during sending or receiving."""
        progress_bar = self.query_one("#progress-bar", ProgressBar)
        progress_bar.update(progress=bytes_action, total=bytes_total)

    # --- Keyboard Action Handlers (Textual bindings) ---

    async def action_scan(self) -> None:
        """Scan network action triggered by 's' key."""
        await self.handle_scan()

    def action_discoverable(self) -> None:
        """Make discoverable action triggered by 'd' key."""
        self.log_message("[green]Device is discoverable on the network.[/green]")

    async def action_connect(self) -> None:
        """Connect action triggered by 'c' key."""
        await self.handle_connect()

    def action_toggle_tab(self) -> None:
        """Toggle active tab action triggered by 't' key."""
        tabbed_content = self.query_one(TabbedContent)
        if tabbed_content.active == "discovery-tab":
            tabbed_content.active = "transfer-tab"
        else:
            tabbed_content.active = "discovery-tab"

    async def action_send_clipboard(self) -> None:
        """Sends the clipboard contents (image or text) to the connected peer."""
        if not self.transfer.writer:
            self.log_message("[red]Cannot send clipboard: Not connected to peer.[/red]")
            return

        # 1. Try to grab image from clipboard first
        img_bytes = get_clipboard_image()
        if img_bytes:
            filename = f"screenshot_{int(time.time())}.png"
            filepath = os.path.join(os.getcwd(), filename)
            try:
                with open(filepath, "wb") as f:
                    f.write(img_bytes)
                self.log_message(f"Captured image from clipboard. Sending {filename} ({len(img_bytes)} bytes)...")
                
                # Reset progress bar
                progress_bar = self.query_one("#progress-bar", ProgressBar)
                progress_bar.update(progress=0, total=len(img_bytes))
                
                success = await self.transfer.send_file(filepath)
                if success:
                    self.log_message(f"[green]Image sent successfully: {filename}[/green]")
                    try:
                        os.remove(filepath)
                    except Exception:
                        pass
                else:
                    self.log_message("[red]Image transfer failed.[/red]")
            except Exception as e:
                self.log_message(f"[red]Error sending clipboard image: {e}[/red]")
            return

        # 2. Try to grab text from clipboard
        try:
            text = pyperclip.paste().strip()
            if text:
                success = await self.transfer.send_chat_message(text)
                if success:
                    from rich.text import Text
                    styled_msg = Text.assemble(
                        ("You (Clipboard Text): ", "cyan"),
                        (text, "")
                    )
                    self.log_message(styled_msg)
                else:
                    self.log_message("[red]Failed to send clipboard text.[/red]")
            else:
                self.log_message("[yellow]Clipboard is empty (no image or text found).[/yellow]")
        except Exception as e:
            self.log_message(f"[red]Error reading clipboard text: {e}[/red]")

    # --- UI Event Handlers ---

    async def on_list_view_selected(self, event: ListView.Selected) -> None:
        """Called when a device is selected by pressing Enter or double-clicking on the ListView."""
        await self.handle_connect()

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        """Called when Enter is pressed in the Input field."""
        if event.input.id == "file-input":
            await self.handle_send()

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        """Fires when any button is pressed in the UI."""
        button_id = event.button.id
        
        if button_id == "btn-scan":
            await self.handle_scan()
        elif button_id == "btn-discoverable":
            self.action_discoverable()
        elif button_id == "btn-connect":
            await self.handle_connect()
        elif button_id == "btn-send":
            await self.handle_send()
        elif button_id == "btn-paste":
            await self.action_send_clipboard()

    async def handle_scan(self):
        """Scans the network for devices and populates the ListView."""
        self.log_message("Scanning for devices on local network...")
        
        # Since scanning blocks for 2 seconds (listening to UDP packets), 
        # we run it in a background thread using asyncio.to_thread 
        # so it doesn't freeze the TUI display!
        devices = await asyncio.to_thread(self.discovery.scan, timeout=2.0)
        
        device_list = self.query_one("#device-list", ListView)
        device_list.clear()
        
        # Keep track of scanned devices to resolve indices during connection
        self.scanned_devices = devices
        
        if not devices:
            self.log_message("[yellow]No devices found.[/yellow]")
            return
            
        for dev in devices:
            # Add each device as a selectable row in the list
            device_list.append(ListItem(Static(f"🖥️ {dev['name']} ({dev['ip']}:{dev['port']})")))
            
        self.log_message(f"[green]Found {len(devices)} device(s)![/green]")

    async def handle_connect(self):
        """Connects to the device selected in the ListView."""
        device_list = self.query_one("#device-list", ListView)
        selected_index = device_list.index
        
        # Verify a device was selected
        if selected_index is None or selected_index < 0 or not getattr(self, "scanned_devices", None):
            self.log_message("[red]Please select a device from the list first.[/red]")
            return
            
        peer = self.scanned_devices[selected_index]
        self.log_message(f"Connecting to peer: {peer['name']} at {peer['ip']}...")
        
        success = await self.transfer.connect(peer['ip'], peer['port'])
        if not success:
            self.log_message("[red]Connection failed. Is the other device listening?[/red]")

    def on_chat_msg_received(self, sender: str, message: str):
        """Callback triggered when a chat message is received."""
        from rich.text import Text
        styled_msg = Text.assemble(
            (f"{sender}: ", "blue"),
            (message, "")
        )
        self.log_message(styled_msg)
        try:
            pyperclip.copy(message)
            self.log_message("[dim](Copied to clipboard)[/dim]")
        except Exception as e:
            self.log_message(f"[red]Failed to copy to clipboard: {e}[/red]")

    async def handle_send(self):
        """Sends the file or text message typed in the input box to the connected peer."""
        file_input = self.query_one("#file-input", Input)
        value = file_input.value.strip()
        
        if not value:
            return
            
        if os.path.exists(value):
            # Send as file
            filename = os.path.basename(value)
            self.log_message(f"Initiating transfer of: {filename}...")
            
            progress_bar = self.query_one("#progress-bar", ProgressBar)
            progress_bar.update(progress=0, total=os.path.getsize(value))

            try:
                success = await self.transfer.send_file(value)
                if success:
                    self.log_message(f"[green]File sent successfully: {filename}[/green]")
                    file_input.value = "" # Clear input box
                else:
                    self.log_message("[red]File transfer failed.[/red]")
            except Exception as e:
                self.log_message(f"[red]Error during transfer: {e}[/red]")
        else:
            # Send as text chat message
            try:
                success = await self.transfer.send_chat_message(value)
                if success:
                    from rich.text import Text
                    styled_msg = Text.assemble(
                        ("You: ", "cyan"),
                        (value, "")
                    )
                    self.log_message(styled_msg)
                    file_input.value = "" # Clear input box
                else:
                    self.log_message("[red]Failed to send message.[/red]")
            except Exception as e:
                self.log_message(f"[red]Error sending message: {e}[/red]")

if __name__ == "__main__":
    import sys
    port = 6000
    if len(sys.argv) > 1:
        try:
            port = int(sys.argv[1])
        except ValueError:
            pass
    app = QShareApp(tcp_port=port)
    app.run()
