{ pkgs, ... }:

let
  sessions = pkgs.callPackage ../../pkgs/odin-sessions { };
in
{
  home.packages = [ sessions ];

  # Login shells and agent tools can order these directories differently.
  # Keep both launchers on the same package, including legacy installations.
  # Private snapshots and the legacy package profile are left in place.
  home.file."bin/odin-sessions" = {
    source = "${sessions}/bin/odin-sessions";
    force = true;
  };
  home.file.".local/bin/odin-sessions" = {
    source = "${sessions}/bin/odin-sessions";
    force = true;
  };
}
