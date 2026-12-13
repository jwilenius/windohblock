# windohblock

windohblock blocks a Windows PC from looking up chosen domains during scheduled time windows.
A home server runs [Blocky](https://github.com/0xERR0R/blocky), a DNS server, in Docker, and the Windows PC uses that server for every DNS lookup.
Blocky passes every lookup on to the router, except lookups of blocked domains during a block window, which fail with `NXDOMAIN` (no such domain).

Two scripts do most of the setup:

| Script | Where it runs | What it does |
|---|---|---|
| `start-server.sh` | On the server | Finds the server's LAN address and the router address, saves them, installs `windohblock.service` so windohblock starts at boot, starts Blocky, and checks that Blocky answers. See [Set up the server](#set-up-the-server). |
| `setup-windows.ps1` | On the Windows PC | Saves the current settings, points the PC's network connections at the server, and turns off secure DNS in Chrome, Edge and Firefox. See [Set up the Windows PC](#set-up-the-windows-pc). |
| `uninstall-windows.ps1` | On the Windows PC | Restores the settings that `setup-windows.ps1` saved. See [Stop or remove windohblock](#stop-or-remove-windohblock). |

## What you need

- A Linux machine that stays on, has Docker with the Compose plugin, and is on the same network as the Windows PC.
  This guide calls it the server.
  On Ubuntu, `sudo apt install docker.io docker-compose-v2 dnsutils` installs Docker, the Compose plugin and `dig`.
  Your user must be in the `docker` group, which `sudo usermod -aG docker $USER` does after you log in again.
- A router that answers DNS on its LAN address.
  `start-server.sh` finds the router address itself and sets it in `config/blocky.yml`, so you do not need to know it.
- Admin rights on the Windows PC and on the router's admin page.

Home networks use different address ranges, for example `192.168.1.x`, `192.168.0.x` or `10.10.10.x`, and none of them is special.
Every address in this guide is found on your own machines with the commands shown below, and the scripts print the addresses they use, so you never need to copy an example address.

## Set up the server

Run every command in this section on the server, from the repository root.

1. **Find the server's LAN address and network card.**

   ```sh
   ip -4 -br addr
   ip link show ens9
   ```

   The first command lists the addresses, for example `ens9 UP 10.10.10.50/24` on a network that uses the `10.10.10.x` range.
   The second command shows the card's MAC address after `link/ether`.
   Replace `ens9` with your card's name.
   You do not need to note the address yet, because `start-server.sh` detects and prints it in step 6.

2. **Reserve the address in the router.**
   Open the router's admin page, find the DHCP reservation or static lease setting, and reserve the server's address for its MAC address.
   Without a reservation, the router can give the server a new address, and Blocky stops answering.

3. **Check the router address.**
   `ip route | grep default` shows the router address after `via`, for example `default via 10.10.10.1`.
   `start-server.sh` sets this address as the upstream under `upstreams.groups.default` in `config/blocky.yml` and prints it, so you normally do not need to edit the file.
   Edit `config/blocky.yml` by hand only if your router does not answer DNS on that address, for example when DNS goes to a separate device.

4. **List the domains to block.**
   Edit `config/focus.txt` and put one domain per line:

   ```text
   *.youtube.com
   *.reddit.com
   ```

   `*.youtube.com` blocks `youtube.com` and every subdomain such as `www.youtube.com`.
   A line without `*.` blocks only that exact name.
   Lines that start with `#` are comments.

5. **Set the schedule.**
   Edit `config/schedule.toml`.
   Each `[[window]]` blocks the domains from `start` up to `end` on the listed days:

   ```toml
   [[window]]
   days = ["mon", "tue", "wed", "thu", "fri"]
   start = "09:00"
   end = "17:00"

   [[window]]
   days = ["sun"]
   start = "22:00"
   end = "06:00"
   ```

   Days are `mon`, `tue`, `wed`, `thu`, `fri`, `sat` and `sun`.
   Write times as quoted `"HH:MM"` strings in the server's local time zone.
   A window whose end is earlier than its start runs past midnight, so the second window above blocks from Sunday 22:00 to Monday 06:00.

6. **Start windohblock.**

   ```sh
   ./start-server.sh
   ```

   `start-server.sh` does these steps:
   - It finds the server's LAN address, the address of the network card that reaches the internet, prints it as `Server address:`, and saves it as `LISTEN_IP` in `.env` and in `server-address.txt`.
     You can also pass an address explicitly: `./start-server.sh 10.10.10.50`.
   - It checks that the address belongs to the server.
   - It finds the router on the default route, prints it as `Router address:`, and sets it as the upstream in `config/blocky.yml`.
   - It installs and enables the systemd service `windohblock.service`, which runs `docker compose up -d` at boot, and asks for your sudo password if the service is missing or out of date.
     The service also starts a socket-activated Docker, so `docker.service` can stay disabled.
   - It starts both containers with `docker compose up -d`.
   - It waits up to 30 seconds for Blocky to answer a lookup of `github.com`, and prints the command to run on the Windows PC.

   When `.env` already exists, `start-server.sh` reuses the `LISTEN_IP` saved there instead of detecting anew.
   You can run `start-server.sh` again at any time.
   After the server gets a new address, run `start-server.sh` with the new address, and run `setup-windows.ps1` again on the PC.
   `windohblock.service` starts both containers after a reboot, so you do not need to run `start-server.sh` at boot.
   If you move the repository folder, run `start-server.sh` again, because the service points at the folder.

7. **Check a blocked domain.**

   ```sh
   dig @<server address> www.youtube.com
   ```

   Use the address that `start-server.sh` printed as `Server address:`, for example `dig @10.10.10.50 www.youtube.com`.
   A blocked domain returns `status: NOERROR` outside a window and `status: NXDOMAIN` inside one.

## Set up the Windows PC

1. **Copy `setup-windows.ps1`, `uninstall-windows.ps1` and `server-address.txt` to the PC, into one folder.**
   `server-address.txt` is the file that `start-server.sh` wrote on the server, and it holds the address that the server actually uses.

2. **Run `setup-windows.ps1`.**
   Open PowerShell as administrator, go to the folder with the files, and run:

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\setup-windows.ps1
   ```

   The script reads the server address from `server-address.txt` and prints `Using the windohblock server at <address>`, so you can check that it uses the address that `start-server.sh` printed as `Server address:`.
   To use another address instead, pass it explicitly, for example on a network that uses the `10.10.10.x` range:

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\setup-windows.ps1 -DnsServer 10.10.10.50
   ```

   The address must be the server's own LAN address, the one from `server-address.txt` or from `start-server.sh`, not an example address from this guide.

   `setup-windows.ps1` does these steps:
   - It checks that the server answers DNS lookups, and stops without changing anything if it does not.
   - It saves the current DNS servers of each network connection and the current browser policies in the hidden file `.windohblock-backup.json` in your user folder, for example `C:\Users\<you>\.windohblock-backup.json`.
     If the file already exists, for example when you run the script a second time, the script keeps the saved settings and adds only connections that the file does not list yet.
   - It makes the server the only IPv4 DNS server of every physical network connection with IPv4, connected or not, so the PC also uses windohblock when it switches between Ethernet and Wi-Fi.
   - It warns about any IPv6 DNS server that a connection gets from the router, because the PC can send lookups to that server and skip windohblock.
   - It sets browser policies that turn off DNS-over-HTTPS (secure DNS) in Chrome, Edge and Firefox, because a browser with secure DNS sends lookups to a public DNS service and skips windohblock.
     The browsers then show "Managed by your organization" and lock the secure DNS setting.
   - It clears the DNS cache.

   To change only some connections, add `-InterfaceAlias "Ethernet"` with the names that `Get-NetAdapter` shows.
   Use this option if the PC connects through a virtual network card, for example a Hyper-V virtual switch, because by default the script changes only physical network cards.

3. **Restart the browsers.**

4. **Check the result.**

   ```powershell
   ipconfig /all
   nslookup www.youtube.com
   ```

   `ipconfig /all` lists only the server's address under DNS Servers.
   Inside a block window, `nslookup` shows the server's address and reports `Non-existent domain`.

### Set up the Windows PC by hand

Use these steps instead of `setup-windows.ps1` if you want to change the settings yourself.

1. Open Settings, go to Network & internet, open the connection you use (Ethernet or Wi-Fi), and select Edit next to DNS server assignment.
2. Choose Manual, turn on IPv4, enter the server's address as Preferred DNS, and leave Alternate DNS empty.
   Do not add a second DNS server, because Windows switches to it when the first one is slow, and blocked lookups then succeed.
3. Set DNS over HTTPS to Off, because Blocky does not serve encrypted DNS.
   Older Windows 11 versions call this setting Preferred DNS encryption, with the value Unencrypted only.
4. Leave IPv6 DNS off.
5. Turn off secure DNS in every browser:
   - Chrome: Settings, Privacy and security, Security, turn off Use secure DNS.
   - Edge: Settings, Privacy, search, and services, Security, turn off Use secure DNS.
   - Firefox: Settings, Privacy & Security, set DNS over HTTPS to Off.
6. Run `ipconfig /flushdns`.

## Everyday use

| Task | What to do |
|---|---|
| Change the schedule | Edit `config/schedule.toml`. The change takes effect within 1 minute without a restart. |
| Change the blocked domains | Edit `config/focus.txt`, then run `docker compose restart blocky`. |
| See whether blocking is on | Run `curl localhost:4000/api/blocking/status` on the server. `"disabledGroups":["focus"]` means the domains are reachable now. Any other answer means they are blocked. |
| See when blocking switched | Run `docker compose logs -f sync`. |
| Block at once when a window starts | Run `ipconfig /flushdns` on the PC, because the PC keeps earlier answers in its cache until they expire. |
| Pause blocking during a window | Remove or shorten the window in `config/schedule.toml`. Turning blocking off through Blocky's API lasts at most 1 minute, because `sync` switches it back on. |

## Stop or remove windohblock

Point the PC back at the router first, or the PC cannot look up any name once the server stops.
Run this in an administrator PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File .\uninstall-windows.ps1
```

`uninstall-windows.ps1` restores the DNS servers and browser policies from `.windohblock-backup.json`, clears the DNS cache, and deletes the file.
Run it as the same Windows user that ran `setup-windows.ps1`, because each user has their own user folder.
If the backup file is missing, or you set up the PC by hand, set DNS server assignment back to Automatic (DHCP) in Settings instead.

Then stop the containers on the server and remove the boot service, or the containers start again at the next boot:

```sh
docker compose down
sudo systemctl disable windohblock.service
sudo rm /etc/systemd/system/windohblock.service
sudo systemctl daemon-reload
```

To stop windohblock for now and keep the boot service, run only `docker compose down`.

## Troubleshooting

- **The PC cannot open any website.**
  The server is off, the containers are stopped, or the server got a new address.
  Run `./start-server.sh` on the server, which starts the containers and reports whether Blocky answers.
  If the containers did not start after a reboot, run `systemctl status windohblock` and `journalctl -u windohblock -b` on the server.
  To get the PC online at once, run `uninstall-windows.ps1` as described in [Stop or remove windohblock](#stop-or-remove-windohblock).
- **`setup-windows.ps1` or `uninstall-windows.ps1` does not start.**
  Windows blocks scripts by default, so start it through `powershell -ExecutionPolicy Bypass -File` as shown in [Set up the Windows PC](#set-up-the-windows-pc).
  `#Requires -RunAsAdministrator` in the error means the PowerShell window does not run as administrator.
- **`docker compose up` fails with `cannot assign requested address`.**
  `LISTEN_IP` in `.env` is not an address of the server.
- **`docker compose up` fails with `address already in use`.**
  Another program on the server already listens on port 53 of that address.
  `sudo ss -lunp 'sport = :53'` shows which program.
- **Another machine gets no answer from the server.**
  Check that `dig @<server address> github.com` works on the server itself, then check the server's firewall.
- **A domain is not blocked.**
  Check these in order:
  - `nslookup` on the PC shows the server's address.
    If it does not, redo [Set up the Windows PC](#set-up-the-windows-pc).
  - The domain line in `config/focus.txt` starts with `*.`, and you restarted Blocky after the edit.
  - The status command in [Everyday use](#everyday-use) reports blocking as on.
  - You ran `ipconfig /flushdns` on the PC and restarted the browser.
- **The schedule does nothing.**
  Run `docker compose logs sync`.
  A line such as `Keeping the current blocking state: Window 0 is invalid` names the mistake in `config/schedule.toml`.
  Until you fix it, blocking stays in whatever state it was in.

## Limits

- Blocking applies only while the PC uses the server, so it stops when the PC uses a VPN or a program with its own secure DNS.
- On another network, a PC set up with `setup-windows.ps1` cannot look up any name, because it still asks the server at home.
  Run `uninstall-windows.ps1` before you take the PC elsewhere.
- Connections that are open when a window starts stay open until the browser closes them.
- After a window ends, a domain can stay blocked for up to 2 minutes, because `sync` checks once a minute and the PC caches a blocked answer for 1 minute.
- If the server is off, the PC cannot look up any name.

## How it works

| Container | Job |
|---|---|
| `blocky` | Answers DNS on `LISTEN_IP:53` and passes lookups on to the router. Its API is available only on the server, at `127.0.0.1:4000`. |
| `sync` | Reads `config/schedule.toml` every minute and switches Blocky's `focus` block list on or off to match. |

Blocky has two block lists:

- The `focus` list holds the domains in `config/focus.txt` and follows the schedule.
- The `doh-canary` list always blocks `use-application-dns.net`, which tells Firefox not to turn on secure DNS by itself.

Blocky turns every block list back on when it restarts, and `sync` switches `focus` back off within 1 minute if the schedule says so.

## Development

Run the unit tests and the linter from the repository root:

```sh
(cd sync && python3 -B -m unittest)
uvx ruff check sync
```
