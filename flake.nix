{
  description = "Jakob's Darwin and NixOS dotfiles";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";
    nix-darwin = {
      url = "github:LnL7/nix-darwin/master";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    home-manager = {
      url = "github:nix-community/home-manager";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    rex = {
      url = "https://pkgs.superlogical.com/rex/nix/stable.tar.gz";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      nix-darwin,
      home-manager,
      rex,
      ...
    }:
    let
      mkDarwin = { username, manageCodexWithHomebrew ? true, extraModules ? [ ] }:
        nix-darwin.lib.darwinSystem {
          system = "aarch64-darwin";
          specialArgs = {
            darwinUsername = username;
            inherit manageCodexWithHomebrew;
          };
          modules = [
            ./darwin.nix
            home-manager.darwinModules.home-manager
            {
              home-manager.useGlobalPkgs = true;
              home-manager.useUserPackages = true;
              home-manager.extraSpecialArgs.darwinUsername = username;
              home-manager.users.${username} = import ./home.nix;
            }
          ] ++ extraModules;
        };
      odinUsername = "jakob";
      linuxSystem = "x86_64-linux";
      linuxPkgs = nixpkgs.legacyPackages.${linuxSystem};
      aiUpdaters = linuxPkgs.callPackage ./pkgs/ai-updaters { };
      localPackagesOverlay = _final: prev: {
        antigravity-cli = prev.callPackage ./pkgs/antigravity-cli { };
        amp-cli = prev.callPackage ./pkgs/amp-cli { };
        claude-code = prev.callPackage ./pkgs/claude-code { };
        codex = prev.callPackage ./pkgs/codex { };
        grok = prev.callPackage ./pkgs/grok { };
        muse = prev.callPackage ./pkgs/muse { };
        opencode = prev.callPackage ./pkgs/opencode { };
      };
    in
    {
      packages.${linuxSystem} = {
        cloud-tools = linuxPkgs.callPackage ./pkgs/cloud-tools { };
        datadog-pup = linuxPkgs.callPackage ./pkgs/datadog-pup { };
        pscale = linuxPkgs.callPackage ./pkgs/pscale { };
        work = linuxPkgs.callPackage ./pkgs/work { };
        odin-sessions = linuxPkgs.callPackage ./pkgs/odin-sessions { };
        t3code = linuxPkgs.callPackage ./pkgs/t3code { };

        inherit (aiUpdaters)
          update-ai-tools
          update-antigravity
          update-amp
          update-claude-code
          update-codex
          update-grok
          update-muse
          update-opencode
          ;

        huginn = linuxPkgs.callPackage ./pkgs/huginn { };

        muninn = linuxPkgs.callPackage ./pkgs/muninn { };

        huginn-base-manifest =
          let
            cfg = self.nixosConfigurations.huginn-base.config;
          in
          linuxPkgs.writeText "huginn-base-manifest.json" (
            builtins.toJSON {
              kernel = "${cfg.system.build.kernel}/${cfg.system.boot.loader.kernelFile}";
              initrd = "${cfg.system.build.initialRamdisk}/${cfg.system.boot.loader.initrdFile}";
              system = "${cfg.system.build.toplevel}";
              cmdline = "console=ttyS0 reboot=t panic=-1 init=${cfg.system.build.toplevel}/init";
            }
          );

        muninn-manifest =
          let
            cfg = self.nixosConfigurations.muninn.config;
            closureInfo = linuxPkgs.closureInfo {
              rootPaths = [ cfg.system.build.toplevel ];
            };
          in
          linuxPkgs.writeText "muninn-manifest.json" (
            builtins.toJSON {
              kernel = "${cfg.system.build.kernel}/${cfg.system.boot.loader.kernelFile}";
              initrd = "${cfg.system.build.initialRamdisk}/${cfg.system.boot.loader.initrdFile}";
              system = "${cfg.system.build.toplevel}";
              registration = "${closureInfo}/registration";
              cmdline = "console=ttyS0 reboot=t panic=-1 init=${cfg.system.build.toplevel}/init muninn.registration=${closureInfo}/registration";
            }
          );
      };

      apps.${linuxSystem} =
        let
          mkUpdaterApp = name: {
            type = "app";
            program = "${self.packages.${linuxSystem}.${name}}/bin/${name}";
          };
        in
        {
          update-ai-tools = mkUpdaterApp "update-ai-tools";
          update-antigravity = mkUpdaterApp "update-antigravity";
          update-amp = mkUpdaterApp "update-amp";
          update-claude-code = mkUpdaterApp "update-claude-code";
          update-codex = mkUpdaterApp "update-codex";
          update-grok = mkUpdaterApp "update-grok";
          update-muse = mkUpdaterApp "update-muse";
          update-opencode = mkUpdaterApp "update-opencode";
        };

      darwinConfigurations."jakobs-goated-inngest-macbook" = mkDarwin {
        username = "jakob";
        manageCodexWithHomebrew = false;
        extraModules = [ ./hosts/darwin/development.nix ];
      };

      darwinConfigurations."jakob-temp-macbook-pro" = mkDarwin {
        username = "jakobtest";
        manageCodexWithHomebrew = false;
        extraModules = [ ./hosts/darwin/jakob-temp-macbook-pro.nix ];
      };

      nixosConfigurations."huginn-base" = nixpkgs.lib.nixosSystem {
        system = linuxSystem;
        modules = [ ./hosts/huginn-base ];
      };

      nixosConfigurations."muninn" = nixpkgs.lib.nixosSystem {
        system = linuxSystem;
        modules = [
          ./hosts/muninn
          home-manager.nixosModules.home-manager
          { nixpkgs.overlays = [ localPackagesOverlay ]; }
          {
            home-manager.useGlobalPkgs = true;
            home-manager.useUserPackages = true;
            home-manager.users.${odinUsername} = import ./homes/muninn.nix;
          }
        ];
      };

      nixosConfigurations."odin" = nixpkgs.lib.nixosSystem {
        system = linuxSystem;
        specialArgs = {
          dotfilesPackages = self.packages.${linuxSystem};
        };
        modules = [
          ./hosts/nixos/odin
          home-manager.nixosModules.home-manager
          { nixpkgs.overlays = [ localPackagesOverlay ]; }
          {
            home-manager.useGlobalPkgs = true;
            home-manager.useUserPackages = true;
            home-manager.users.${odinUsername}.imports = [
              ./homes/odin.nix
              ./modules/home/t3code.nix
              rex.homeManagerModules.default
              ./modules/home/odin-rex.nix
            ];
          }
        ];
      };
    };
}
