{
  description = "Reusable GitHub Actions shared across GenLayer repositories";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    systems.url = "github:nix-systems/default";

    git-hooks = {
      url = "github:cachix/git-hooks.nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  # No `packages.default`: this repo ships YAML that GitHub interprets and the
  # scripts it runs, there is nothing to build. The flake exists for the hooks
  # and the dev shell.
  outputs =
    inputs@{ self, nixpkgs, ... }:
    let
      lib = nixpkgs.lib;
      forEachSystem = lib.genAttrs (import inputs.systems);
    in
    {
      # git-hooks.nix hooks for consumers: `(lib.hooks pkgs).check-commit-message // { args = [ ... ]; }`
      lib.hooks =
        pkgs:
        let
          python = lib.getExe pkgs.python3;
          scripts = ./support/scripts;
        in
        {
          check-commit-message = {
            enable = true;
            name = "check commit message";
            description = "Validate the commit message against conventional-commit rules.";
            entry = "${python} ${scripts}/check-commit-message.py --message-file";
            language = "system";
            stages = [ "commit-msg" ];
          };

          markdown-local-links = {
            enable = true;
            name = "markdown local links";
            description = "Check that local links and anchors in Markdown files resolve.";
            entry = "${python} ${scripts}/md-local-links.py";
            language = "system";
            types = [ "markdown" ];
          };
        };

      formatter = forEachSystem (
        system:
        let
          pkgs = import nixpkgs { inherit system; };
          config = self.checks.${system}.pre-commit-check.config;
          inherit (config) package configFile;
        in
        pkgs.writeShellScriptBin "pre-commit-run" ''
          ${pkgs.lib.getExe package} run --all-files --config ${configFile}
        ''
      );

      checks = forEachSystem (
        system:
        let
          pkgs = import nixpkgs { inherit system; };
        in
        {
          unit-tests =
            pkgs.runCommand "unit-tests"
              {
                nativeBuildInputs = [
                  pkgs.python3
                  pkgs.git
                ];
              }
              ''
                cp -r ${./support} support
                chmod -R u+w support
                HOME="$TMPDIR" PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s support/tests
                touch "$out"
              '';

          pre-commit-check = inputs.git-hooks.lib.${system}.run {
            src = ./.;
            hooks = self.lib.hooks pkgs // {
              nixfmt.enable = true;

              # Settings in ruff.toml
              ruff.enable = true;
              ruff-format.enable = true;

              actionlint.enable = true;

              # `check-yaml` parses; it does not know the action schema. It
              # still catches the failure mode that actually happens here — an
              # unquoted `on:` or a botched block scalar in a long description.
              check-yaml.enable = true;

              prettier = {
                enable = true;
                files = "\\.(json|md|markdown|ya?ml)$";
              };
            };
          };
        }
      );

      devShells = forEachSystem (
        system:
        let
          pkgs = import nixpkgs { inherit system; };
          inherit (self.checks.${system}.pre-commit-check) shellHook enabledPackages;
        in
        {
          default = pkgs.mkShell {
            inherit shellHook;
            buildInputs = enabledPackages ++ [
              pkgs.actionlint
              pkgs.python3
            ];
          };
        }
      );
    };
}
