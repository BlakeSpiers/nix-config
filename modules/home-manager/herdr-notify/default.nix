{ lib, pkgs, ... }:

# Push an alert to the phone when a Herdr session needs an answer or finishes, and
# nobody has dealt with it for a minute. Route steps that finish stay quiet.
# The server is modules/nixos/ntfy.

let
  herdr-notify = pkgs.writers.writePython3Bin "herdr-notify" {
    flakeIgnore = [ "E501" ];
  } (builtins.readFile ./herdr-notify.py);
in
{
  systemd.user.services.herdr-notify = {
    Unit.Description = "Phone alerts for Herdr sessions";
    Install.WantedBy = [ "default.target" ];
    Service = {
      ExecStart = lib.getExe herdr-notify;
      Environment = [
        "HC=${pkgs.herdr-core}/bin/hc"
        "NTFY_URL=http://127.0.0.1:2586"
        "NTFY_TOPIC=herdr"
      ];
      Restart = "always";
      RestartSec = 5;
    };
  };
}
