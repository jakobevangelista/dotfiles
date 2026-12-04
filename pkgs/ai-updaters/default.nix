{
  coreutils,
  curl,
  git,
  gnused,
  jq,
  nix,
  writeShellApplication,
}:

let
  runtimeInputs = [
    coreutils
    curl
    git
    gnused
    jq
    nix
  ];

  repoRootSnippet = ''
    repo_root="''${DOTFILES_REPO_ROOT:-}"
    if [ -z "''${repo_root}" ]; then
      repo_root="$(git -C "$PWD" rev-parse --show-toplevel)"
    else
      repo_root="$(git -C "''${repo_root}" rev-parse --show-toplevel)"
    fi
  '';

  nixCommand = "nix --extra-experimental-features 'nix-command flakes'";

  updateAntigravity = writeShellApplication {
    name = "update-antigravity";
    inherit runtimeInputs;
    text = ''
      usage() {
        cat <<'EOF'
      Usage: update-antigravity [--force]

      Updates pkgs/antigravity-cli/manifest.json from Google's official Linux
      x64 release manifest and verifies that the resulting Nix package builds.
      EOF
      }

      force=false
      manifest_url="https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/linux_amd64.json"

      if [ "''${1:-}" = "-h" ] || [ "''${1:-}" = "--help" ]; then
        usage
        exit 0
      elif [ "''${1:-}" = "--force" ]; then
        force=true
      elif [ -n "''${1:-}" ]; then
        usage >&2
        exit 1
      fi

      ${repoRootSnippet}

      manifest_file="''${repo_root}/pkgs/antigravity-cli/manifest.json"
      flake_attr="path:''${repo_root}#nixosConfigurations.odin.pkgs.antigravity-cli"

      if [ ! -f "''${manifest_file}" ]; then
        echo "Missing manifest file: ''${manifest_file}" >&2
        exit 1
      fi

      manifest_json="$(curl -fsSL "''${manifest_url}")"
      version="$(printf '%s' "''${manifest_json}" | jq -er '.version')"

      if [[ ! "''${version}" =~ ^[0-9]+\.[0-9]+\.[0-9]+([-.+][0-9A-Za-z.-]+)?$ ]]; then
        echo "Invalid Antigravity CLI version: ''${version}" >&2
        exit 1
      fi

      if ! printf '%s' "''${manifest_json}" | jq -e '
        (.url | type == "string" and startswith("https://storage.googleapis.com/antigravity-public/antigravity-cli/")) and
        (.sha512 | type == "string" and test("^[0-9a-fA-F]{128}$"))
      ' >/dev/null; then
        echo "Invalid Antigravity CLI manifest for ''${version}." >&2
        exit 1
      fi

      current_manifest="$(jq -S . "''${manifest_file}")"
      new_manifest="$(printf '%s' "''${manifest_json}" | jq -S .)"
      if [ "''${current_manifest}" = "''${new_manifest}" ] && [ "''${force}" != true ]; then
        echo "Antigravity CLI is already pinned to ''${version}. Use --force to rebuild."
        exit 0
      fi

      backup="$(mktemp)"
      cp "''${manifest_file}" "''${backup}"
      tmp_home=""

      restore_on_error() {
        local status=$?
        if [ "''${status}" -ne 0 ]; then
          cp "''${backup}" "''${manifest_file}"
          echo "Restored ''${manifest_file} after failed update." >&2
        fi
        rm -f "''${backup}"
        if [ -n "''${tmp_home}" ]; then
          rm -rf "''${tmp_home}"
        fi
        exit "''${status}"
      }
      trap restore_on_error EXIT

      printf '%s\n' "''${manifest_json}" | jq . > "''${manifest_file}"

      echo "Building Antigravity CLI ''${version}..."
      out_path="$(${nixCommand} build --no-update-lock-file --no-link --print-out-paths "''${flake_attr}")"
      tmp_home="$(mktemp -d)"
      actual_version="$(HOME="''${tmp_home}" "''${out_path}/bin/agy" --version)"

      if [[ "''${actual_version}" != *"''${version}"* ]]; then
        echo "Built Antigravity CLI reported ''${actual_version}, expected ''${version}." >&2
        exit 1
      fi

      trap - EXIT
      rm -f "''${backup}"
      rm -rf "''${tmp_home}"

      echo "Updated ''${manifest_file}"
    '';
  };

  updateAmp = writeShellApplication {
    name = "update-amp";
    inherit runtimeInputs;
    text = ''
      usage() {
        cat <<'EOF'
      Usage: update-amp [latest|VERSION] [--force]

      Updates pkgs/amp-cli/default.nix to the official Amp Linux x64 binary
      and verifies that the resulting Nix package builds.

      Examples:
        nix run .#update-amp
        nix run .#update-amp -- latest
        nix run .#update-amp -- 0.0.1785775571-g90a48e
      EOF
      }

      requested_version="''${1:-latest}"
      force=false
      base_url="https://static.ampcode.com/cli"
      platform="linux-x64"

      if [ "''${requested_version}" = "-h" ] || [ "''${requested_version}" = "--help" ]; then
        usage
        exit 0
      fi

      if [ "''${2:-}" = "--force" ]; then
        force=true
      elif [ -n "''${2:-}" ]; then
        usage >&2
        exit 1
      fi

      ${repoRootSnippet}

      package_file="''${repo_root}/pkgs/amp-cli/default.nix"
      flake_attr="path:''${repo_root}#nixosConfigurations.odin.pkgs.amp-cli"

      if [ ! -f "''${package_file}" ]; then
        echo "Missing package file: ''${package_file}" >&2
        exit 1
      fi

      if [ "''${requested_version}" = "latest" ]; then
        version="$(curl -fsSL "''${base_url}/cli-version.txt")"
        version="$(printf '%s' "''${version}" | tr -d '\r' | head -n 1 | tr -d '[:space:]')"
      else
        version="''${requested_version#v}"
      fi

      if [[ ! "''${version}" =~ ^[0-9]+\.[0-9]+\.[0-9]+-g[0-9a-fA-F]+$ ]]; then
        echo "Invalid Amp version: ''${version}" >&2
        exit 1
      fi

      checksum="$(curl -fsSL "''${base_url}/''${version}/''${platform}-amp.sha256")"
      checksum="$(printf '%s' "''${checksum}" | tr -d '[:space:]')"

      if [[ ! "''${checksum}" =~ ^[0-9a-fA-F]{64}$ ]]; then
        echo "Could not determine the Linux x64 checksum for Amp ''${version}." >&2
        exit 1
      fi

      hash="$(${nixCommand} hash convert --hash-algo sha256 --to sri "''${checksum}")"
      current_version="$(sed -n 's/^[[:space:]]*version = "\([^"]*\)";/\1/p' "''${package_file}" | head -n 1)"
      current_hash="$(sed -n 's/^[[:space:]]*hash = "\([^"]*\)";/\1/p' "''${package_file}" | head -n 1)"

      if [ "''${current_version}" = "''${version}" ] && [ "''${current_hash}" = "''${hash}" ] && [ "''${force}" != true ]; then
        echo "Amp is already pinned to ''${version}. Use --force to rebuild."
        exit 0
      fi

      escape_sed_replacement() {
        printf '%s' "$1" | sed -e 's/[\/&]/\\&/g'
      }

      escaped_hash="$(escape_sed_replacement "''${hash}")"
      backup="$(mktemp)"
      cp "''${package_file}" "''${backup}"

      restore_on_error() {
        local status=$?
        if [ "''${status}" -ne 0 ]; then
          cp "''${backup}" "''${package_file}"
          echo "Restored ''${package_file} after failed update." >&2
        fi
        rm -f "''${backup}"
        exit "''${status}"
      }
      trap restore_on_error EXIT

      sed -i -E 's/^(  version = ")([^"]+)(";)/\1'"''${version}"'\3/' "''${package_file}"
      sed -i -E 's/^(    hash = ")sha256-[^"]+(";)/\1'"''${escaped_hash}"'\2/' "''${package_file}"

      echo "Building Amp ''${version}..."
      out_path="$(${nixCommand} build --no-link --print-out-paths "''${flake_attr}")"
      tmp_home="$(mktemp -d)"
      actual_version="$(HOME="''${tmp_home}" AMP_SKIP_UPDATE_CHECK=1 "''${out_path}/bin/amp" --version)"
      rm -rf "''${tmp_home}"

      if [[ "''${actual_version}" != *"''${version}"* ]]; then
        echo "Built Amp reported ''${actual_version}, expected ''${version}." >&2
        exit 1
      fi

      trap - EXIT
      rm -f "''${backup}"

      echo "Updated ''${package_file}"
      echo "checksum: ''${checksum}"
      echo "hash: ''${hash}"
    '';
  };

  updateClaudeCode = writeShellApplication {
    name = "update-claude-code";
    inherit runtimeInputs;
    text = ''
      usage() {
        cat <<'EOF'
      Usage: update-claude-code [latest|VERSION] [--force]

      Updates pkgs/claude-code/manifest.json to an upstream Claude Code release
      and verifies that the resulting Nix package builds.

      Examples:
        nix run .#update-claude-code
        nix run .#update-claude-code -- latest
        nix run .#update-claude-code -- 2.1.201
      EOF
      }

      requested_version="''${1:-latest}"
      force=false
      base_url="https://downloads.claude.ai/claude-code-releases"

      if [ "''${requested_version}" = "-h" ] || [ "''${requested_version}" = "--help" ]; then
        usage
        exit 0
      fi

      if [ "''${2:-}" = "--force" ]; then
        force=true
      elif [ -n "''${2:-}" ]; then
        usage >&2
        exit 1
      fi

      ${repoRootSnippet}

      manifest_file="''${repo_root}/pkgs/claude-code/manifest.json"
      flake_attr="path:''${repo_root}#nixosConfigurations.odin.pkgs.claude-code"

      if [ ! -f "''${manifest_file}" ]; then
        echo "Missing manifest file: ''${manifest_file}" >&2
        exit 1
      fi

      if [ "''${requested_version}" = "latest" ]; then
        version="$(curl -fsSL "''${base_url}/latest")"
      else
        version="''${requested_version#v}"
      fi

      if [ -z "''${version}" ]; then
        echo "Could not determine Claude Code version." >&2
        exit 1
      fi

      if [[ ! "''${version}" =~ ^[0-9]+\.[0-9]+\.[0-9]+([-.+][0-9A-Za-z.-]+)?$ ]]; then
        echo "Invalid Claude Code version: ''${version}" >&2
        exit 1
      fi

      manifest_json="$(curl -fsSL "''${base_url}/''${version}/manifest.json")"
      manifest_version="$(printf '%s' "''${manifest_json}" | jq -r '.version')"
      linux_x64_checksum="$(printf '%s' "''${manifest_json}" | jq -r '.platforms["linux-x64"].checksum')"

      if [ "''${manifest_version}" != "''${version}" ]; then
        echo "Manifest version ''${manifest_version} did not match requested ''${version}." >&2
        exit 1
      fi

      if [[ ! "''${linux_x64_checksum}" =~ ^[0-9a-fA-F]{64}$ ]]; then
        echo "Manifest for ''${version} is missing a linux-x64 checksum." >&2
        exit 1
      fi

      current_version="$(jq -r '.version' "''${manifest_file}")"

      if [ "''${current_version}" = "''${version}" ] && [ "''${force}" != true ]; then
        echo "Claude Code is already pinned to ''${version}. Use --force to rebuild."
        exit 0
      fi

      backup="$(mktemp)"
      cp "''${manifest_file}" "''${backup}"

      restore_on_error() {
        local status=$?
        if [ "''${status}" -ne 0 ]; then
          cp "''${backup}" "''${manifest_file}"
          echo "Restored ''${manifest_file} after failed update." >&2
        fi
        rm -f "''${backup}"
        exit "''${status}"
      }
      trap restore_on_error EXIT

      run_claude_version() {
        local out_path tmp_home status
        out_path="$1"
        tmp_home="$(mktemp -d)"

        set +e
        HOME="''${tmp_home}" "''${out_path}/bin/claude" --version
        status=$?
        set -e

        rm -rf "''${tmp_home}"
        return "''${status}"
      }

      printf '%s\n' "''${manifest_json}" | jq . > "''${manifest_file}"

      echo "Building Claude Code ''${version}..."
      out_path="$(${nixCommand} build --no-link --print-out-paths "''${flake_attr}")"
      actual_version="$(run_claude_version "''${out_path}")"

      if [[ "''${actual_version}" != *"''${version}"* ]]; then
        echo "Built Claude Code reported ''${actual_version}, expected ''${version}." >&2
        exit 1
      fi

      trap - EXIT
      rm -f "''${backup}"

      echo "Updated ''${manifest_file}"
      echo "linux-x64 checksum: ''${linux_x64_checksum}"
    '';
  };

  updateCodex = writeShellApplication {
    name = "update-codex";
    inherit runtimeInputs;
    text = ''
      usage() {
        cat <<'EOF'
      Usage: update-codex [latest|VERSION] [--force]

      Updates pkgs/codex/default.nix to the official upstream Codex standalone
      Linux x64 package, then verifies that the resulting Nix package builds.

      Examples:
        nix run .#update-codex
        nix run .#update-codex -- latest
        nix run .#update-codex -- 0.136.0
        nix run .#update-codex -- rust-v0.136.0
      EOF
      }

      requested_version="''${1:-latest}"
      force=false
      asset_name="codex-package-x86_64-unknown-linux-musl.tar.gz"

      if [ "''${requested_version}" = "-h" ] || [ "''${requested_version}" = "--help" ]; then
        usage
        exit 0
      fi

      if [ "''${2:-}" = "--force" ]; then
        force=true
      elif [ -n "''${2:-}" ]; then
        usage >&2
        exit 1
      fi

      ${repoRootSnippet}

      package_file="''${repo_root}/pkgs/codex/default.nix"
      flake_attr="path:''${repo_root}#nixosConfigurations.odin.pkgs.codex"

      if [ ! -f "''${package_file}" ]; then
        echo "Missing package file: ''${package_file}" >&2
        exit 1
      fi

      if [ "''${requested_version}" = "latest" ]; then
        release_url="https://api.github.com/repos/openai/codex/releases/latest"
      else
        version="''${requested_version#rust-v}"
        version="''${version#v}"
        release_url="https://api.github.com/repos/openai/codex/releases/tags/rust-v''${version}"
      fi

      release_json="$(curl -fsSL "''${release_url}")"
      version="$(printf '%s' "''${release_json}" | jq -r '.tag_name | sub("^rust-v"; "")')"

      if [ -z "''${version}" ] || [ "''${version}" = "null" ]; then
        echo "Could not determine Codex version." >&2
        exit 1
      fi

      if [[ ! "''${version}" =~ ^[0-9]+\.[0-9]+\.[0-9]+([-.+][0-9A-Za-z.-]+)?$ ]]; then
        echo "Invalid Codex version: ''${version}" >&2
        exit 1
      fi

      digest="$(printf '%s' "''${release_json}" \
        | jq -r --arg name "''${asset_name}" '.assets[] | select(.name == $name) | .digest' \
        | head -n 1)"

      if [[ ! "''${digest}" =~ ^sha256:[0-9a-fA-F]{64}$ ]]; then
        echo "Could not find SHA-256 digest for ''${asset_name} in rust-v''${version}." >&2
        exit 1
      fi

      hash="$(${nixCommand} hash convert --hash-algo sha256 --to sri "''${digest#sha256:}")"
      current_version="$(sed -n 's/^[[:space:]]*version = "\([^"]*\)";/\1/p' "''${package_file}" | head -n 1)"
      current_hash="$(sed -n 's/^[[:space:]]*hash = "\([^"]*\)";/\1/p' "''${package_file}" | head -n 1)"

      if [ "''${current_version}" = "''${version}" ] && [ "''${current_hash}" = "''${hash}" ] && [ "''${force}" != true ]; then
        echo "Codex is already pinned to ''${version}. Use --force to rebuild."
        exit 0
      fi

      escape_sed_replacement() {
        printf '%s' "$1" | sed -e 's/[\/&]/\\&/g'
      }

      escaped_hash="$(escape_sed_replacement "''${hash}")"
      backup="$(mktemp)"
      cp "''${package_file}" "''${backup}"

      restore_on_error() {
        local status=$?
        if [ "''${status}" -ne 0 ]; then
          cp "''${backup}" "''${package_file}"
          echo "Restored ''${package_file} after failed update." >&2
        fi
        rm -f "''${backup}"
        exit "''${status}"
      }
      trap restore_on_error EXIT

      sed -i -E 's/^(  version = ")([^"]+)(";)/\1'"''${version}"'\3/' "''${package_file}"
      sed -i -E 's/^(    hash = ")sha256-[^"]+(";)/\1'"''${escaped_hash}"'\2/' "''${package_file}"

      echo "Building Codex ''${version}..."
      out_path="$(${nixCommand} build --no-link --print-out-paths "''${flake_attr}")"
      actual_version="$("''${out_path}/bin/codex" --version)"

      if [[ "''${actual_version}" != *"''${version}"* ]]; then
        echo "Built Codex reported ''${actual_version}, expected ''${version}." >&2
        exit 1
      fi

      trap - EXIT
      rm -f "''${backup}"

      echo "Updated ''${package_file}"
      echo "hash: ''${hash}"
    '';
  };

  updateGrok = writeShellApplication {
    name = "update-grok";
    inherit runtimeInputs;
    text = ''
      usage() {
        cat <<'EOF'
      Usage: update-grok [latest|VERSION] [--force]

      Updates pkgs/grok/default.nix to the official xAI Grok Linux x64
      binary and verifies that the resulting Nix package builds.

      Examples:
        nix run .#update-grok
        nix run .#update-grok -- latest
        nix run .#update-grok -- 0.2.102
      EOF
      }

      requested_version="''${1:-latest}"
      force=false
      base_url_primary="https://x.ai/cli"
      base_url_fallback="https://storage.googleapis.com/grok-build-public-artifacts/cli"
      platform="linux-x86_64"

      if [ "''${requested_version}" = "-h" ] || [ "''${requested_version}" = "--help" ]; then
        usage
        exit 0
      fi

      if [ "''${2:-}" = "--force" ]; then
        force=true
      elif [ -n "''${2:-}" ]; then
        usage >&2
        exit 1
      fi

      ${repoRootSnippet}

      package_file="''${repo_root}/pkgs/grok/default.nix"
      flake_attr="path:''${repo_root}#nixosConfigurations.odin.pkgs.grok"

      if [ ! -f "''${package_file}" ]; then
        echo "Missing package file: ''${package_file}" >&2
        exit 1
      fi

      if [ "''${requested_version}" = "latest" ]; then
        version="$(curl -fsSL "''${base_url_primary}/stable" || curl -fsSL "''${base_url_fallback}/stable")"
        version="$(printf '%s' "''${version}" | tr -d '\r' | head -n 1 | tr -d '[:space:]')"
      else
        version="''${requested_version#v}"
      fi

      if [ -z "''${version}" ]; then
        echo "Could not determine Grok version." >&2
        exit 1
      fi

      if [[ ! "''${version}" =~ ^[0-9]+\.[0-9]+\.[0-9]+([-.+][0-9A-Za-z._]+)?$ ]]; then
        echo "Invalid Grok version: ''${version}" >&2
        exit 1
      fi

      primary_artifact="''${base_url_primary}/grok-''${version}-''${platform}"
      fallback_artifact="''${base_url_fallback}/grok-''${version}-''${platform}"

      prefetch_json="$(${nixCommand} store prefetch-file --json "''${primary_artifact}")" \
        || prefetch_json="$(${nixCommand} store prefetch-file --json "''${fallback_artifact}")" \
        || {
          echo "Could not fetch Grok artifact for ''${version}." >&2
          exit 1
        }

      hash="$(printf '%s' "''${prefetch_json}" | jq -r '.hash')"

      if [[ ! "''${hash}" =~ ^sha256-[A-Za-z0-9+/=]+$ ]]; then
        echo "Could not determine Nix hash for Grok ''${version}." >&2
        exit 1
      fi

      current_version="$(sed -n 's/^[[:space:]]*version = "\([^"]*\)";/\1/p' "''${package_file}" | head -n 1)"
      current_hash="$(sed -n 's/^[[:space:]]*hash = "\([^"]*\)";/\1/p' "''${package_file}" | head -n 1)"

      if [ "''${current_version}" = "''${version}" ] && [ "''${current_hash}" = "''${hash}" ] && [ "''${force}" != true ]; then
        echo "Grok is already pinned to ''${version}. Use --force to rebuild."
        exit 0
      fi

      escape_sed_replacement() {
        printf '%s' "$1" | sed -e 's/[\/&]/\\&/g'
      }

      escaped_hash="$(escape_sed_replacement "''${hash}")"
      backup="$(mktemp)"
      cp "''${package_file}" "''${backup}"

      restore_on_error() {
        local status=$?
        if [ "''${status}" -ne 0 ]; then
          cp "''${backup}" "''${package_file}"
          echo "Restored ''${package_file} after failed update." >&2
        fi
        rm -f "''${backup}"
        exit "''${status}"
      }
      trap restore_on_error EXIT

      sed -i -E 's/^(  version = ")([^"]+)(";)/\1'"''${version}"'\3/' "''${package_file}"
      sed -i -E 's/^(    hash = ")sha256-[^"]+(";)/\1'"''${escaped_hash}"'\2/' "''${package_file}"

      echo "Building Grok ''${version}..."
      out_path="$(${nixCommand} build --no-link --print-out-paths "''${flake_attr}")"
      tmp_home="$(mktemp -d)"
      actual_version="$(HOME="''${tmp_home}" "''${out_path}/bin/grok" --version)"
      rm -rf "''${tmp_home}"

      if [[ "''${actual_version}" != *"''${version}"* ]]; then
        echo "Built Grok reported ''${actual_version}, expected ''${version}." >&2
        exit 1
      fi

      trap - EXIT
      rm -f "''${backup}"

      echo "Updated ''${package_file}"
      echo "hash: ''${hash}"
    '';
  };

  updateMuse = writeShellApplication {
    name = "update-muse";
    inherit runtimeInputs;
    text = ''
      usage() {
        cat <<'EOF'
      Usage: update-muse [latest|VERSION] [--force]

      Updates pkgs/muse/manifest.json to an official Muse stable release
      and verifies that the resulting Nix package builds.

      Examples:
        nix run .#update-muse
        nix run .#update-muse -- latest
        nix run .#update-muse -- 1.4.7-R6101.1
      EOF
      }

      requested_version="''${1:-latest}"
      force=false
      channel_url="https://api.meta.ai/muse-code/channels/muse-stable"
      base_url="https://lookaside.facebook.com/lookaside/muse/download/"

      if [ "''${requested_version}" = "-h" ] || [ "''${requested_version}" = "--help" ]; then
        usage
        exit 0
      fi

      if [ "$#" -gt 2 ]; then
        usage >&2
        exit 1
      elif [ "''${2:-}" = "--force" ]; then
        force=true
      elif [ -n "''${2:-}" ]; then
        usage >&2
        exit 1
      fi

      ${repoRootSnippet}

      manifest_file="''${repo_root}/pkgs/muse/manifest.json"
      flake_attr="path:''${repo_root}#nixosConfigurations.odin.pkgs.muse"

      if [ ! -f "''${manifest_file}" ]; then
        echo "Missing manifest file: ''${manifest_file}" >&2
        exit 1
      fi

      if [ "''${requested_version}" = "latest" ]; then
        version="$(curl -fsSL "''${channel_url}" | jq -er '.version')"
      else
        version="''${requested_version#v}"
      fi

      if [[ ! "''${version}" =~ ^[0-9]+\.[0-9]+\.[0-9]+-R[0-9]+(\.[0-9]+)?$ ]]; then
        echo "Invalid Muse version: ''${version}" >&2
        exit 1
      fi

      manifest_json="$(curl -fsSL "''${base_url}?channel=muse&version=''${version}&file=manifest.json")"
      if ! printf '%s' "''${manifest_json}" | jq -e --arg version "''${version}" '
        .version == $version and
        .checksum_algorithm == "sha256" and
        (.artifacts.x86_linux.checksum | test("^[0-9a-fA-F]{64}$")) and
        (.artifacts.x86_linux.url | startswith("https://lookaside.facebook.com/")) and
        (.artifacts.x86_linux.size | type == "number" and . > 0)
      ' >/dev/null; then
        echo "Invalid Muse manifest for ''${version}." >&2
        exit 1
      fi

      current_manifest="$(jq -S . "''${manifest_file}")"
      new_manifest="$(printf '%s' "''${manifest_json}" | jq -S .)"
      if [ "''${current_manifest}" = "''${new_manifest}" ] && [ "''${force}" != true ]; then
        echo "Muse is already pinned to ''${version}. Use --force to rebuild."
        exit 0
      fi

      backup="$(mktemp)"
      cp "''${manifest_file}" "''${backup}"
      tmp_home=""

      restore_on_error() {
        local status=$?
        if [ "''${status}" -ne 0 ]; then
          cp "''${backup}" "''${manifest_file}"
          echo "Restored ''${manifest_file} after failed update." >&2
        fi
        rm -f "''${backup}"
        if [ -n "''${tmp_home}" ]; then
          rm -rf "''${tmp_home}"
        fi
        exit "''${status}"
      }
      trap restore_on_error EXIT

      printf '%s\n' "''${manifest_json}" | jq . > "''${manifest_file}"

      echo "Building Muse ''${version}..."
      out_path="$(${nixCommand} build --no-update-lock-file --no-link --print-out-paths "''${flake_attr}")"
      tmp_home="$(mktemp -d)"
      actual_version="$(cd "''${tmp_home}" && HOME="''${tmp_home}" "''${out_path}/bin/muse" --version)"

      if [[ "''${actual_version}" != *"''${version}"* ]]; then
        echo "Built Muse reported ''${actual_version}, expected ''${version}." >&2
        exit 1
      fi

      echo "Updated ''${manifest_file}"
    '';
  };

  updateOpencode = writeShellApplication {
    name = "update-opencode";
    inherit runtimeInputs;
    text = ''
      usage() {
        cat <<'EOF'
      Usage: update-opencode [latest|VERSION] [--force]

      Updates pkgs/opencode/default.nix to the official upstream OpenCode
      prebuilt Linux x64 binary and verifies that the resulting Nix package
      builds.

      Examples:
        nix run .#update-opencode
        nix run .#update-opencode -- latest
        nix run .#update-opencode -- 1.18.27
        nix run .#update-opencode -- v1.18.27
      EOF
      }

      requested_version="''${1:-latest}"
      force=false
      asset_name="opencode-linux-x64.tar.gz"

      if [ "''${requested_version}" = "-h" ] || [ "''${requested_version}" = "--help" ]; then
        usage
        exit 0
      fi

      if [ "''${2:-}" = "--force" ]; then
        force=true
      elif [ -n "''${2:-}" ]; then
        usage >&2
        exit 1
      fi

      ${repoRootSnippet}

      package_file="''${repo_root}/pkgs/opencode/default.nix"
      flake_attr="path:''${repo_root}#nixosConfigurations.odin.pkgs.opencode"

      if [ ! -f "''${package_file}" ]; then
        echo "Missing package file: ''${package_file}" >&2
        exit 1
      fi

      if [ "''${requested_version}" = "latest" ]; then
        version="$(curl -fsSL https://api.github.com/repos/anomalyco/opencode/releases/latest \
          | jq -r '.tag_name | sub("^v"; "")')"
      else
        version="''${requested_version#v}"
      fi

      if [ -z "''${version}" ] || [ "''${version}" = "null" ]; then
        echo "Could not determine OpenCode version." >&2
        exit 1
      fi

      if [[ ! "''${version}" =~ ^[0-9]+\.[0-9]+\.[0-9]+([-.+][0-9A-Za-z.-]+)?$ ]]; then
        echo "Invalid OpenCode version: ''${version}" >&2
        exit 1
      fi

      artifact="https://github.com/anomalyco/opencode/releases/download/v''${version}/''${asset_name}"

      prefetch_json="$(${nixCommand} store prefetch-file --json "''${artifact}")" \
        || {
          echo "Could not fetch OpenCode artifact for ''${version}." >&2
          exit 1
        }

      hash="$(printf '%s' "''${prefetch_json}" | jq -r '.hash')"

      if [[ ! "''${hash}" =~ ^sha256-[A-Za-z0-9+/=]+$ ]]; then
        echo "Could not determine Nix hash for OpenCode ''${version}." >&2
        exit 1
      fi

      current_version="$(sed -n 's/^[[:space:]]*version = "\([^"]*\)";/\1/p' "''${package_file}" | head -n 1)"
      current_hash="$(sed -n 's/^[[:space:]]*hash = "\([^"]*\)";/\1/p' "''${package_file}" | head -n 1)"

      if [ "''${current_version}" = "''${version}" ] && [ "''${current_hash}" = "''${hash}" ] && [ "''${force}" != true ]; then
        echo "OpenCode is already pinned to ''${version}. Use --force to rebuild."
        exit 0
      fi

      escape_sed_replacement() {
        printf '%s' "$1" | sed -e 's/[\/&]/\\&/g'
      }

      escaped_hash="$(escape_sed_replacement "''${hash}")"
      backup="$(mktemp)"
      cp "''${package_file}" "''${backup}"

      restore_on_error() {
        local status=$?
        if [ "''${status}" -ne 0 ]; then
          cp "''${backup}" "''${package_file}"
          echo "Restored ''${package_file} after failed update." >&2
        fi
        rm -f "''${backup}"
        exit "''${status}"
      }
      trap restore_on_error EXIT

      sed -i -E 's/^(  version = ")([^"]+)(";)/\1'"''${version}"'\3/' "''${package_file}"
      sed -i -E 's/^(    hash = ")sha256-[^"]+(";)/\1'"''${escaped_hash}"'\2/' "''${package_file}"

      echo "Building OpenCode ''${version}..."
      out_path="$(${nixCommand} build --no-link --print-out-paths "''${flake_attr}")"
      tmp_home="$(mktemp -d)"
      actual_version="$(HOME="''${tmp_home}" "''${out_path}/bin/opencode" --version)"
      rm -rf "''${tmp_home}"

      if [[ "''${actual_version}" != *"''${version}"* ]]; then
        echo "Built OpenCode reported ''${actual_version}, expected ''${version}." >&2
        exit 1
      fi

      trap - EXIT
      rm -f "''${backup}"

      echo "Updated ''${package_file}"
      echo "hash: ''${hash}"
    '';
  };

  updateAiTools = writeShellApplication {
    name = "update-ai-tools";
    runtimeInputs = [ coreutils ];
    text = ''
      usage() {
        cat <<'EOF'
      Usage: update-ai-tools [--force]

      Updates the locally pinned Odin AI CLI packages to their latest upstream
      releases and verifies each changed package builds.

      Packages:
        - Antigravity CLI
        - Amp
        - Claude Code
        - Codex
        - Grok
        - Muse
        - OpenCode
      EOF
      }

      force_arg=()

      if [ "''${1:-}" = "-h" ] || [ "''${1:-}" = "--help" ]; then
        usage
        exit 0
      elif [ "''${1:-}" = "--force" ]; then
        force_arg=(--force)
      elif [ -n "''${1:-}" ]; then
        usage >&2
        exit 1
      fi

      echo "==> update-antigravity"
      "${updateAntigravity}/bin/update-antigravity" "''${force_arg[@]}"

      echo "==> update-amp"
      "${updateAmp}/bin/update-amp" latest "''${force_arg[@]}"

      echo "==> update-claude-code"
      "${updateClaudeCode}/bin/update-claude-code" latest "''${force_arg[@]}"

      echo "==> update-codex"
      "${updateCodex}/bin/update-codex" latest "''${force_arg[@]}"

      echo "==> update-grok"
      "${updateGrok}/bin/update-grok" latest "''${force_arg[@]}"

      echo "==> update-muse"
      "${updateMuse}/bin/update-muse" latest "''${force_arg[@]}"

      echo "==> update-opencode"
      "${updateOpencode}/bin/update-opencode" latest "''${force_arg[@]}"
    '';
  };
in
{
  "update-ai-tools" = updateAiTools;
  "update-antigravity" = updateAntigravity;
  "update-amp" = updateAmp;
  "update-claude-code" = updateClaudeCode;
  "update-codex" = updateCodex;
  "update-grok" = updateGrok;
  "update-muse" = updateMuse;
  "update-opencode" = updateOpencode;
}
