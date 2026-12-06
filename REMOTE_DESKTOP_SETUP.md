# Remote desktop setup for Gazebo

Use XFCE and xrdp to view Gazebo on the remote Ubuntu server from Windows.
Connect through an SSH tunnel rather than exposing the remote desktop port.

Only Gazebo needs the remote desktop. Candidate generation (`improve.py`),
Docker C++ tests, and Ollama run from a plain SSH terminal.

These instructions target Ubuntu 24.04. Installation requires sudo permission.
Enter passwords only at interactive prompts. If a password was previously
shared, rotate it before continuing.

Use your existing SSH connection, `azureuser@130.131.248.86`. If you
reuse the server from `ms_robotics_simple_e2e` and its remote desktop already
works, skip to [step 2](#2-create-a-secure-ssh-tunnel-from-windows).

## 1. Install the desktop on Ubuntu

In local PowerShell:

```powershell
ssh azureuser@130.131.248.86
```

In the remote SSH terminal:

```bash
sudo apt update
sudo apt install -y xfce4 xrdp xorgxrdp mesa-utils
```

Configure XFCE for this user's remote desktop session:

```bash
printf '%s\n' 'startxfce4' > ~/.xsession
```

This replaces any existing personal desktop-session configuration in
`~/.xsession`. Back up that file first if it already contains configuration
you want to keep.

Enable and check xrdp:

```bash
sudo adduser xrdp ssl-cert
sudo systemctl enable --now xrdp
sudo systemctl restart xrdp
sudo systemctl status xrdp --no-pager
```

The service should report `active (running)`. Continue only if installation
and service startup succeed.

## 2. Create a secure SSH tunnel from Windows

The tunnel lets Windows Remote Desktop reach xrdp on the server through your
existing encrypted SSH connection. It maps your PC's local
`127.0.0.1:13389` to the server's `127.0.0.1:3389`:

```text
Windows mstsc -> 127.0.0.1:13389 -> SSH tunnel -> server 127.0.0.1:3389 (xrdp)
```

Open a new local PowerShell terminal:

```powershell
ssh -N -L 127.0.0.1:13389:127.0.0.1:3389 -o ExitOnForwardFailure=yes azureuser@130.131.248.86
```

`-L` creates the local-to-remote port forward, `-N` opens no remote shell,
and `ExitOnForwardFailure=yes` makes SSH exit if it cannot establish the
forward. Keep this terminal open while using the remote desktop.

Enter your SSH password. No output after authentication is normal. If SSH
returns to the PowerShell prompt or reports
an error, the tunnel is not running; resolve that error before continuing.

In a second local PowerShell terminal, check the forwarded port:

```powershell
Test-NetConnection 127.0.0.1 -Port 13389
```

Expect `TcpTestSucceeded : True`. If it is `False`, do not attempt Remote
Desktop yet: start the tunnel above and keep its terminal open.
This checks the local listener only; xrdp must also be running on the server.

Do not open port 3389 in a cloud network security group or the server firewall.
The tunnel uses existing SSH access. Keep SSH restricted to trusted client
addresses. Do not expose ROS DDS, Gazebo transport, the Ollama API (port
11434), or the Docker daemon publicly.

This tunnel is only for the remote desktop. SSH terminal commands and Docker
or Ollama running on the server do not need it.

## 3. Connect using Windows Remote Desktop

1. Press **Win+R**, enter `mstsc`, and press Enter.
2. Set the computer address to `127.0.0.1:13389`.
3. Select **Connect**.
4. At the xrdp login screen, select **Xorg**.
5. Log in with your server username and current password.

The XFCE desktop should appear. If a certificate warning appears, verify the
remote endpoint and certificate before proceeding.

Alternatively, launch the connection directly from the second local
PowerShell terminal:

```powershell
mstsc /v:127.0.0.1:13389
```

## 4. Check graphics inside the remote desktop

Open a terminal inside the XFCE desktop, not in the plain SSH session:

```bash
echo "$DISPLAY"
glxinfo -B
```

`DISPLAY` should now have a value set by the desktop session. Do not manually
guess or override it.

Gazebo Harmonic's Ogre2 renderer requires OpenGL 3.3 or newer. A software
renderer such as `llvmpipe` may work but can be slow. The GPU lidar also
requires working graphics rendering, even on a server without a physical GPU.

A local model running on the same server competes with Gazebo for CPU, memory,
and GPU. Do not run `improve.py` while evaluating a simulation if the server is
small; slow rendering lowers the lidar rate and can change robot behavior.

## 5. Launch the robot simulation

First complete the setup and build steps in [PROJECT_GUIDE.md](PROJECT_GUIDE.md).
Then run these commands in the terminal inside the remote desktop:

```bash
cd ~/simple_robot_selfcode_ws
source /opt/ros/jazzy/setup.bash
source install/setup.bash
ros2 launch simple_robot simulation.launch.py
```

Gazebo should display the blue robot and orange obstacles. Keep the launch
terminal open. Stop the application with Ctrl+C.

This launches the controller most recently built in that workspace. To evaluate
a generated candidate, build it in a separate workspace as described in
[PROJECT_GUIDE.md](PROJECT_GUIDE.md#7-review-and-simulate-a-candidate), and
source that workspace instead.

If rendering fails on a server without GPU acceleration, stop the failed launch
and try software rendering:

```bash
LIBGL_ALWAYS_SOFTWARE=1 ros2 launch simple_robot simulation.launch.py
```

Software rendering does not guarantee compatibility. Check `glxinfo -B` and
Gazebo's terminal errors if the GUI or lidar still fails.

## Troubleshooting

- **Tunnel reports the local port is in use:** choose another local port, such
  as `13390`, in both the tunnel command and Remote Desktop address.
- **Black screen or session exits:** inspect `~/.xsession-errors` if present,
  and run `sudo journalctl -u xrdp -u xrdp-sesman --no-pager -n 100`.
- **No DISPLAY value:** open a terminal inside XFCE rather than plain SSH.
- **Robot package is not found:** build the remote workspace successfully and
  source its `install/setup.bash`.
- **Gazebo opens but no scans arrive:** verify OpenGL support and inspect the
  Gazebo terminal for sensor/rendering errors.
- **Simulation is much slower than before:** check whether Ollama or a Docker
  candidate test is running (`top`), and wait for it to finish.

### Remote Desktop cannot connect to 127.0.0.1:13389

1. Run `Test-NetConnection 127.0.0.1 -Port 13389` in local PowerShell. If it
   reports `False`, nothing is accepting connections on that local port.
   Start the SSH tunnel from step 2 and keep its terminal open.
2. If the local port check succeeds but Remote Desktop still fails, open a
   separate SSH session:

   ```powershell
   ssh azureuser@130.131.248.86
   ```

3. In that remote SSH terminal, check xrdp:

   ```bash
   sudo systemctl status xrdp --no-pager
   sudo ss -ltnp 'sport = :3389'
   ```

   Expect an active service and a listener on port 3389 that accepts
   connections to `127.0.0.1`.

4. If xrdp is installed but stopped, restart it and repeat the checks:

   ```bash
   sudo systemctl restart xrdp
   ```

   If it is not installed, complete step 1. If startup fails, inspect:

   ```bash
   sudo journalctl -u xrdp -u xrdp-sesman --no-pager -n 100
   ```

5. Retry `mstsc /v:127.0.0.1:13389` from local PowerShell with the tunnel
   still open. Watch the tunnel terminal for forwarding errors. A
   `connect failed: Connection refused` message indicates the server-side
   xrdp listener is unavailable; `administratively prohibited` indicates
   an SSH forwarding restriction that the server administrator must review.

Do not open port 3389 to work around a tunnel failure.

When finished, stop the simulation, log out of the remote desktop, and press
Ctrl+C in the local SSH tunnel terminal.
