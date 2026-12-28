{ ... }:

# ntfy push server for the phone, reachable only over the tailnet: port 2586 is
# never opened on the LAN, and tailscale0 is a trusted interface.
#
# The phone's ntfy app subscribes to topic `herdr` on http://nixos:2586.
# modules/home-manager/herdr-notify publishes to it.
{
  services.ntfy-sh = {
    enable = true;
    settings = {
      base-url = "http://nixos:2586";
      listen-http = ":2586";
    };
  };

  # The topic has no password, and the firewall also trusts NordVPN's interface,
  # so only answer this machine and Tailscale addresses.
  systemd.services.ntfy-sh.serviceConfig = {
    IPAddressDeny = "any";
    IPAddressAllow = [ "localhost" "100.64.0.0/10" "fd7a:115c:a1e0::/48" ];
  };
}
