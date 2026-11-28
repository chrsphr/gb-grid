{
  description = "GB power grid energy database (BMRS Insights ingester)";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-25.11";
    flake-utils.url = "github:numtide/flake-utils";
  };

  outputs = { self, nixpkgs, flake-utils }:
    flake-utils.lib.eachDefaultSystem (system:
      let
        pkgs = import nixpkgs { inherit system; };
        python = pkgs.python313;

        gb-grid = python.pkgs.buildPythonApplication {
          pname = "gb-grid";
          version = "0.1.0";
          pyproject = true;
          src = ./.;

          build-system = with python.pkgs; [ hatchling ];

          # nixpkgs ships psycopg2 (source build); the wheel asks for
          # psycopg2-binary. They're functionally identical at runtime.
          pythonRemoveDeps = [ "psycopg2-binary" ];

          dependencies = with python.pkgs; [
            httpx
            tenacity
            psycopg
            psycopg-pool
            psycopg2
            yoyo-migrations
            pydantic
            typer
            structlog
            python-dateutil
            pandas
          ];

          doCheck = false;
        };

        gb-grid-ingest = pkgs.rustPlatform.buildRustPackage {
          pname = "gb-grid-ingest";
          version = "0.1.0";
          src = ./ingester;
          cargoLock.lockFile = ./ingester/Cargo.lock;

          # The tests need a live Postgres (plus the Python `gb-grid migrate`
          # to bootstrap a scratch DB) and so are exercised in the devShell /
          # CI, not the sandboxed nix build.
          doCheck = false;
        };

        # The web UI: a static SvelteKit build (HTML/JS/CSS, plus .gz/.br
        # siblings). Served by nginx in the NixOS module, which also proxies
        # /api to PostgREST. Update npmDepsHash after changing
        # web/package-lock.json (`prefetch-npm-deps web/package-lock.json`).
        gb-grid-web = pkgs.buildNpmPackage {
          pname = "gb-grid-web";
          version = "0.1.0";
          src = ./web;
          nodejs = pkgs.nodejs_22;
          npmDepsHash = "sha256-IbL8j82hsGvFtH+d2YjCG2sD1RdCpfHigFmrmgRp42Q=";
          installPhase = ''
            runHook preInstall
            cp -r build $out
            runHook postInstall
          '';
        };

        gb-grid-power-tiles = pkgs.writeShellApplication {
          name = "gb-grid-power-tiles";
          runtimeInputs = with pkgs; [ python3 curl osmium-tool tippecanoe ];
          text = ''
            exec python3 ${./tools/tiles/build_power_tiles.py} "$@"
          '';
        };
      in {
        packages.default = gb-grid;
        packages.gb-grid = gb-grid;
        packages.ingester = gb-grid-ingest;
        packages.gb-grid-ingest = gb-grid-ingest;
        packages.gb-grid-web = gb-grid-web;
        packages.gb-grid-power-tiles = gb-grid-power-tiles;

        # Toolchain-only dev shell. The services (Postgres + PostgREST) come from
        # docker-compose — the single source of truth shared with non-Nix users
        # — so this shell only provides the language toolchain and a psql client,
        # all pointed at the compose Postgres on 127.0.0.1:5433.
        devShells.default = pkgs.mkShell {
          packages = with pkgs; [
            python313
            uv
            postgresql_16   # psql / pg_isready / pg_dump client tools
            just
            ruff
            cargo
            rustc
            nodejs_22   # web UI (web/): npm run dev / build / check
            osmium-tool # power map PMTiles builder (tools/tiles/build_power_tiles.py)
            tippecanoe
            stdenv.cc.cc.lib   # libstdc++.so.6 for prebuilt wheels (pyzmq, etc.)
            zlib
          ];

          # uv installs prebuilt manylinux wheels that dlopen against glibc-style
          # paths. On NixOS we must point them at the Nix-provided libs.
          LD_LIBRARY_PATH = pkgs.lib.makeLibraryPath [
            pkgs.stdenv.cc.cc.lib
            pkgs.zlib
          ];

          shellHook = ''
            export UV_PYTHON=${pkgs.python313}/bin/python
            export PYTHONDONTWRITEBYTECODE=1

            # Connect to the docker-compose Postgres (see docker-compose.yml).
            export PGHOST=127.0.0.1
            export PGPORT=5433
            export PGUSER=gb_grid
            export PGPASSWORD=gbgrid
            export PGDATABASE=gb_grid
            export GB_GRID_DATABASE_URL="postgresql://gb_grid:gbgrid@127.0.0.1:5433/gb_grid"

            # Bring up the data services via the one orchestrator: docker compose.
            if command -v docker >/dev/null 2>&1; then
              echo "[gb-grid] starting db + postgrest via docker compose"
              docker compose up -d db postgrest >/dev/null 2>&1 || \
                echo "[gb-grid] 'docker compose up' failed — is the docker daemon running?"
              # Wait for Postgres to accept connections before migrating.
              for _ in $(seq 1 30); do
                pg_isready -q -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" && break
                sleep 1
              done
            else
              echo "[gb-grid] docker not found — enable virtualisation.docker.enable,"
              echo "          or run 'docker compose up -d' yourself, then re-enter the shell."
            fi

            if [ ! -d .venv ]; then
              uv sync --quiet --all-extras || true
            fi
            export PATH="$PWD/.venv/bin:$PATH"

            # Apply any pending migrations (idempotent) against the compose DB.
            if [ -x .venv/bin/gb-grid ]; then
              gb-grid migrate >/dev/null 2>&1 || true
            fi

            echo "gb-grid devShell — db on $PGHOST:$PGPORT, API on http://127.0.0.1:3001"
            echo "  web UI: cd web && npm install && npm run dev   (http://localhost:5173)"
          '';
        };
      }) // {
        # NixOS module that bundles Postgres + the ingester + the web UI.
        # Consumers pass the app derivation via specialArgs as `gb-grid-pkg`.
        nixosModules.default = import ./nix/module.nix;
      };
}
