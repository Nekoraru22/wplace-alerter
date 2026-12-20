import os
import re
import ipaddress
import sys
import json
import time
import shutil
import threading

from dotenv import load_dotenv
from PIL import Image
from pydantic import ValidationError
from flask import Flask, request, jsonify, send_from_directory
from werkzeug.middleware.proxy_fix import ProxyFix

# Load .env before anything reads the environment
load_dotenv()

from controllers.auth import Auth
from controllers.colors import Color, color_config, quantize_image
from controllers.wplace import WPlace, WPlaceArtInterface


# Load arts data
ARTS_DATA = {}
TIME_BETWEEN_PROJECT_CHECKS = 2
__semaforo = threading.Semaphore(1)

def ensure_arts_file():
    """
    Create an empty data/arts.json on the first run.
    """
    if os.path.exists('data/arts.json'):
        return
    os.makedirs('data', exist_ok=True)
    with open('data/arts.json', 'w') as file:
        json.dump({
            "discord_webhook": "",
            "cooldown_between_checks": 300,
            "automated_checks": False,
            "arts": {}
        }, file, indent=4)
    print("Created an empty data/arts.json")

def load_arts_data():
    global ARTS_DATA
    __semaforo.acquire()
    try:
        with open('data/arts.json', 'r') as file:
            new_data = json.load(file)
            ARTS_DATA.clear()
            ARTS_DATA.update(new_data)
    except Exception as e:
        print(f"Error loading arts data: {e}")
    finally:
        __semaforo.release()

def save_arts_data():
    global ARTS_DATA
    __semaforo.acquire()
    try:
        with open('data/arts.json', 'w+') as file:
            json.dump(ARTS_DATA, file, indent=4)
    except Exception as e:
        print(f"Error saving arts data: {e}")
    finally:
        __semaforo.release()

ensure_arts_file()
load_arts_data()
WPLACE = WPlace(ARTS_DATA)


# Flask app setup
DATA_DIR = os.path.abspath('data')
MIN_COOLDOWN_BETWEEN_CHECKS = 30  # seconds
DISCORD_WEBHOOK_PATTERN = re.compile(
    r'^https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/webhooks/\d+/[\w-]+$'
)
EDITABLE_PROJECT_FIELDS = {"track", "check_transparent_pixels", "griefed", "api_image", "start_coords", "end_coords"}
PROJECT_IMAGES = {"original.png", "new.png"}

app = Flask(__name__,  static_folder='data/frontend_build/browser', static_url_path='')
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024  # 10 MB uploads max

class ClientFilter:
    """
    WSGI middleware that decides who can talk to the app, looking at the real TCP peer:
      - Reverse proxies (TRUSTED_PROXY_IPS): their X-Forwarded-* headers are trusted.
      - Local networks (LAN_NETWORKS): allowed directly, their X-Forwarded-* headers are
        dropped so they cannot spoof their IP.
      - Anyone else: 403, so nobody can skip the proxy by hitting the port directly.
    """
    def __init__(self, wsgi_app, proxied_app, proxy_ips: set, lan_networks: list):
        self.wsgi_app = wsgi_app
        self.proxied_app = proxied_app
        self.proxy_ips = proxy_ips
        self.lan_networks = lan_networks

    def _in_lan(self, addr: str) -> bool:
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            return False
        if ip.version == 6 and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        return any(ip in network for network in self.lan_networks)

    def __call__(self, environ, start_response):
        peer = environ.get("REMOTE_ADDR", "")
        if peer in self.proxy_ips:
            return self.proxied_app(environ, start_response)
        if self._in_lan(peer):
            for key in [k for k in environ if k.startswith("HTTP_X_FORWARDED_")]:
                del environ[key]
            return self.wsgi_app(environ, start_response)
        print(f"[SECURITY] Rejected connection from {peer} (not in TRUSTED_PROXY_IPS or LAN_NETWORKS)")
        start_response("403 Forbidden", [("Content-Type", "text/plain")])
        return [b"Forbidden"]


def parse_networks(value: str) -> list:
    networks = []
    for item in value.split(","):
        item = item.strip()
        if not item:
            continue
        try:
            networks.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            print(f"[CONFIG ERROR] Invalid network in LAN_NETWORKS: {item}", file=sys.stderr)
            sys.exit(1)
    return networks


# HOST is where the app is reachable from (it decides the strict security checks).
# LISTEN_HOST overrides only the bind address, e.g. 0.0.0.0 inside Docker while
# docker compose publishes the port on HOST.
HOST = os.getenv("HOST", "127.0.0.1")
LISTEN_HOST = os.getenv("LISTEN_HOST", HOST)
PORT = int(os.getenv("PORT", "5000"))
EXPOSED = HOST not in ("127.0.0.1", "localhost", "::1")

# Trust X-Forwarded-* only from the given number of reverse proxies in front of the app
TRUSTED_PROXIES = int(os.getenv("TRUSTED_PROXIES", "0"))
TRUSTED_PROXY_IPS = {ip.strip() for ip in os.getenv("TRUSTED_PROXY_IPS", "").split(",") if ip.strip()}
LAN_NETWORKS = parse_networks(os.getenv("LAN_NETWORKS", ""))

direct_app = app.wsgi_app
proxied_app = direct_app
if TRUSTED_PROXIES > 0:
    proxied_app = ProxyFix(direct_app, x_for=TRUSTED_PROXIES, x_proto=TRUSTED_PROXIES, x_host=TRUSTED_PROXIES)

if TRUSTED_PROXY_IPS or LAN_NETWORKS:
    # Outermost layer: checks the real TCP peer before ProxyFix rewrites it
    app.wsgi_app = ClientFilter(direct_app, proxied_app, TRUSTED_PROXY_IPS, LAN_NETWORKS)
else:
    app.wsgi_app = proxied_app
    if EXPOSED and TRUSTED_PROXIES > 0:
        print("[SECURITY] WARNING: listening on the network behind a proxy without TRUSTED_PROXY_IPS. "
              "Anyone reaching the port directly can spoof their IP.")

try:
    AUTH = Auth(app, strict=EXPOSED)
except RuntimeError as e:
    print(f"[CONFIG ERROR] {e}", file=sys.stderr)
    sys.exit(1)


@app.after_request
def security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Content-Security-Policy", "frame-ancestors 'none'; object-src 'none'; base-uri 'self'")
    if response.mimetype == "application/json" or request.path.startswith("/data/"):
        response.headers["Cache-Control"] = "no-store"
    return response


def project_dir(name: str) -> str:
    """
    Folder of a project, refusing any name that would escape the data folder.
    """
    path = os.path.realpath(os.path.join(DATA_DIR, name))
    if os.path.dirname(path) != DATA_DIR or name in ("", ".", ".."):
        raise ValueError(f"Invalid project name: {name}")
    return path + os.sep


def validation_message(e: ValidationError) -> str:
    errors = []
    for error in e.errors():
        field = ".".join(str(loc) for loc in error['loc'])
        errors.append(f"{field}: {error['msg']}")
    return "Validation error: " + "; ".join(errors)


# Routes
@app.get('/')
def index():
    return app.send_static_file('index.html')


@app.get('/data/<project>/<filename>')
def project_image(project, filename):
    """
    Serve only the images of existing projects (requires login).
    """
    load_arts_data()
    if project not in ARTS_DATA["arts"] or filename not in PROJECT_IMAGES:
        return jsonify(message="Not found."), 404
    return send_from_directory(project_dir(project), filename)


@app.get('/projects')
def list_projects():
    load_arts_data()

    for project in ARTS_DATA["arts"]:
        ARTS_DATA["arts"][project]["name"] = project

    return jsonify(list(ARTS_DATA["arts"].values()))


@app.post('/projects/<name>/check')
def check_project(name):
    load_arts_data()
    if name not in ARTS_DATA["arts"]:
        return jsonify(message=f"Project {name} does not exist."), 400

    # Create folder if it doesn't exist
    path = project_dir(name)
    os.makedirs(path, exist_ok=True)

    # Check for changes
    try:
        message, response = WPLACE.check_change(name)
        return jsonify(message=message, response=response), 200
    except ValueError as e:
        return jsonify(message=str(e)), 400


@app.post('/projects/check')
def check_all_projects():
    load_arts_data()
    responses = []
    try:
        for i, name in enumerate(ARTS_DATA["arts"]):
            if not ARTS_DATA["arts"][name]["track"]:
                continue

            # Create folder if it doesn't exist
            path = project_dir(name)
            os.makedirs(path, exist_ok=True)

            # Check for changes
            _, response = WPLACE.check_change(name)
            responses.append(response)

            # Sleep for 5 seconds between checks to avoid rate limiting
            if i < len(ARTS_DATA["arts"]) - 1:
                time.sleep(TIME_BETWEEN_PROJECT_CHECKS)
        return jsonify(message="All projects checked successfully.", responses=responses), 200
    except Exception as e:
        return jsonify(message=str(e)), 400


@app.put('/projects/<project>/edit')
def edit_project(project):
    load_arts_data()
    if project not in ARTS_DATA["arts"]:
        return jsonify(message=f"Project {project} does not exist."), 404
    try:
        data = request.get_json(silent=True)
        if not data or not isinstance(data, dict):
            return jsonify(message="No data provided."), 400

        # Only known fields can be changed, and the result must still be a valid project
        current = ARTS_DATA["arts"][project]
        updated = {**current, **{k: v for k, v in data.items() if k in EDITABLE_PROJECT_FIELDS}}
        updated["name"] = project
        validated = WPlaceArtInterface(**updated)

        current.update({
            "track": validated.track,
            "check_transparent_pixels": validated.check_transparent_pixels,
            "griefed": validated.griefed,
            "api_image": validated.api_image,
            "start_coords": {"x": validated.start_coords.x, "y": validated.start_coords.y},
            "end_coords": {"x": validated.end_coords.x, "y": validated.end_coords.y},
        })
        current.pop("name", None)

        # Save changes to file
        save_arts_data()
    except ValidationError as e:
        return jsonify(message=validation_message(e)), 400
    except Exception as e:
        return jsonify(message=str(e)), 400
    return jsonify(message=f"Project {project} edited successfully."), 200


@app.post('/projects')
def add_project():
    load_arts_data()
    data = request.get_json(silent=True)

    if not data or not isinstance(data, dict):
        return jsonify(message="No data provided."), 400
    if "name" not in data:
        return jsonify(message="Project name is required."), 400
    name = data["name"]
    if name in ARTS_DATA["arts"]:
        return jsonify(message=f"Project {name} already exists."), 400

    try:
        # Validate data using Pydantic
        validated_project = WPlaceArtInterface(**data)
        
        # Add project
        ARTS_DATA["arts"][name] = {
            "track": validated_project.track,
            "check_transparent_pixels": validated_project.check_transparent_pixels,
            "last_checked": validated_project.last_checked,
            "griefed": validated_project.griefed,
            "api_image": validated_project.api_image,
            "start_coords": {"x": validated_project.start_coords.x, "y": validated_project.start_coords.y},
            "end_coords": {"x": validated_project.end_coords.x, "y": validated_project.end_coords.y}
        }

        # Save changes to file
        save_arts_data()

        # Check for changes after adding
        if validated_project.track:
            path = project_dir(name)
            os.makedirs(path, exist_ok=True)
            _, response = WPLACE.check_change(name)
            return jsonify(message=f"Project {name} added and checked successfully.", response=response), 200
    except ValidationError as e:
        return jsonify(message=validation_message(e)), 400
    
    except Exception as e:
        return jsonify(message=str(e)), 400
    
    return jsonify(message=f"Project {name} added successfully."), 200


@app.delete('/projects/<project>')
def delete_project(project):
    load_arts_data()
    if project not in ARTS_DATA["arts"]:
        return jsonify(message=f"Project {project} does not exist."), 404
    try:
        del ARTS_DATA["arts"][project]

        # Save changes to file
        save_arts_data()

        # Delete project folder
        path = project_dir(project)
        shutil.rmtree(path, ignore_errors=True)
    except Exception as e:
        return jsonify(message=str(e)), 400
    return jsonify(message=f"Project {project} deleted successfully."), 200


@app.get('/config/colors')
def get_colors():
    return jsonify([{
        "name": color.name,
        "rgb": color_config.get_rgb(color.name),
        "enabled": color_config.get_bool(color.name)
    } for color in Color])


@app.put('/config/colors')
def update_colors():
    data = request.get_json(silent=True)
    if not data or not isinstance(data.get("colors"), dict):
        return jsonify(message="No data provided."), 400

    valid_names = {color.name for color in Color}
    for color_name, enabled in data["colors"].items():
        if color_name not in valid_names or not isinstance(enabled, bool):
            return jsonify(message=f"Invalid color setting: {color_name}"), 400

    for color_name, enabled in data["colors"].items():
        color_config.set_bool(color_name, enabled)
    color_config.save_config()
    return jsonify(message="Colors updated successfully."), 200


@app.get('/projects/automation')
def get_automation_info():
    load_arts_data()
    return jsonify({
        "discord_webhook": ARTS_DATA["discord_webhook"],
        "cooldown_between_checks": ARTS_DATA["cooldown_between_checks"],
        "automated_checks": ARTS_DATA["automated_checks"]
    }), 200


@app.put('/projects/automation')
def update_automation_info():
    load_arts_data()
    data = request.get_json(silent=True)
    if not data or not isinstance(data, dict):
        return jsonify(message="No data provided."), 400

    webhook = data.get("discord_webhook", ARTS_DATA["discord_webhook"])
    if not isinstance(webhook, str):
        return jsonify(message="Invalid Discord webhook URL."), 400
    webhook = webhook.strip()
    if webhook and not DISCORD_WEBHOOK_PATTERN.match(webhook):
        return jsonify(message="Invalid Discord webhook URL, it must look like https://discord.com/api/webhooks/<id>/<token>."), 400

    try:
        cooldown = int(data.get("cooldown_between_checks", ARTS_DATA["cooldown_between_checks"]))
    except (TypeError, ValueError):
        return jsonify(message="Cooldown must be a number of seconds."), 400
    if cooldown < MIN_COOLDOWN_BETWEEN_CHECKS:
        return jsonify(message=f"Cooldown must be at least {MIN_COOLDOWN_BETWEEN_CHECKS} seconds."), 400

    ARTS_DATA["discord_webhook"] = webhook
    ARTS_DATA["cooldown_between_checks"] = cooldown

    save_arts_data()
    return jsonify(message="Information updated successfully."), 200


@app.put('/projects/automation/toggle')
def toggle_automation_checks():
    load_arts_data()
    data = request.get_json(silent=True)
    if not data or not isinstance(data.get("automated_checks"), bool):
        return jsonify(message="No data provided."), 400

    ARTS_DATA["automated_checks"] = data["automated_checks"]
    save_arts_data()
    return jsonify(message=f"Automated checks {'enabled' if data['automated_checks'] else 'disabled'} successfully."), 200


@app.post('/projects/<project>/original')
def upload_original(project):
    load_arts_data()
    if project not in ARTS_DATA["arts"]:
        return jsonify(message=f"Project {project} does not exist."), 404
    if 'file' not in request.files:
        return jsonify(message="No file provided."), 400
    file = request.files['file']
    if file.filename == '':
        return jsonify(message="No file selected."), 400
    path = project_dir(project)
    os.makedirs(path, exist_ok=True)
    original_path = os.path.join(path, 'original.png')

    # Only accept real PNG images
    try:
        with Image.open(file.stream) as image:
            if image.format != "PNG":
                return jsonify(message="The file must be a PNG image."), 400
            image.verify()
    except Exception:
        return jsonify(message="The file is not a valid PNG image."), 400
    file.stream.seek(0)

    tmp_path = os.path.join(path, 'original.png.upload')
    file.save(tmp_path)
    os.replace(tmp_path, original_path)

    # Snap edited/antialiased colors to the palette, they can never be repainted
    try:
        fixed = quantize_image(original_path)
    except Exception as e:
        return jsonify(message=f"original.png saved but could not be quantized: {e}"), 200

    if fixed:
        return jsonify(message=f"original.png updated successfully ({fixed} pixels snapped to the palette)."), 200
    return jsonify(message="original.png updated successfully."), 200


@app.post('/projects/<project>/original/quantize')
def quantize_original(project):
    load_arts_data()
    if project not in ARTS_DATA["arts"]:
        return jsonify(message=f"Project {project} does not exist."), 404

    original_path = f"data/{project}/original.png"
    if not os.path.exists(original_path):
        return jsonify(message=f"No original.png found for project {project}."), 404

    only_owned = bool((request.json or {}).get("only_owned", False)) if request.is_json else False
    try:
        fixed = quantize_image(original_path, only_owned=only_owned)
    except Exception as e:
        return jsonify(message=f"Error quantizing original.png: {e}"), 500

    if fixed:
        return jsonify(message=f"{fixed} pixels snapped to the closest palette color."), 200
    return jsonify(message="original.png already uses only palette colors."), 200


@app.get('/projects/<project>/logs')
def get_project_logs(project):
    load_arts_data()
    if project not in ARTS_DATA["arts"]:
        return jsonify(message=f"Project {project} does not exist."), 404
    log_path = f"data/{project}/changes.log"
    if not os.path.exists(log_path):
        return jsonify(message=f"No logs found for project {project}."), 404
    try:
        with open(log_path, 'r') as file:
            logs = file.readlines()[:10000]
        return jsonify(message=''.join(logs)), 200
    except Exception as e:
        return jsonify(message=str(e)), 400
    

@app.get('/projects/<project>/fix-command')
def get_project_fix_command(project):
    load_arts_data()
    if project not in ARTS_DATA["arts"]:
        return jsonify(message=f"Project {project} does not exist."), 404
    log_path = f"data/{project}/fix_pixels.js"
    if not os.path.exists(log_path):
        return jsonify(message=f"No fix command found for project {project}."), 404

    limit = request.args.get('limit', type=int)

    try:
        with open(log_path, 'r') as file:
            fix_command = file.read()

        if limit is not None and limit > 0:
            # Find pixelData array and limit its elements
            match = re.search(r'const pixelData = \[', fix_command)
            if match:
                start_idx = match.end()
                # Parse the array manually to handle nested arrays
                bracket_count = 1
                idx = start_idx
                elements = []
                element_start = start_idx

                while bracket_count > 0 and idx < len(fix_command):
                    char = fix_command[idx]
                    if char == '[':
                        bracket_count += 1
                    elif char == ']':
                        bracket_count -= 1
                        if bracket_count == 1:
                            # End of an element
                            elements.append(fix_command[element_start:idx+1].strip().strip(',').strip())
                            element_start = idx + 1
                    idx += 1

                # Limit elements and reconstruct
                limited_elements = [e for e in elements[:limit] if e.startswith('[')]
                prefix = fix_command[:match.end()]
                suffix = fix_command[idx-1:]
                fix_command = prefix + ', '.join(limited_elements) + suffix

        return jsonify(message=fix_command), 200
    except Exception as e:
        return jsonify(message=str(e)), 400


def automated_check_loop():
    """
    Loop to perform automated checks based on configuration.
    """
    global ARTS_DATA
    
    while True:
        load_arts_data()
        if ARTS_DATA.get("automated_checks", False):
            cooldown = max(int(ARTS_DATA.get("cooldown_between_checks", 300)), MIN_COOLDOWN_BETWEEN_CHECKS)
            
            try:
                print(f"[AUTOMATION] Starting automated check at {time.strftime('%Y-%m-%d %H:%M:%S')}")
                for i, name in enumerate(ARTS_DATA["arts"]):
                    if not ARTS_DATA["arts"][name]["track"]:
                        continue
                    
                    path = project_dir(name)
                    os.makedirs(path, exist_ok=True)
                    
                    WPLACE.check_change(name)
                    
                    if i < len(ARTS_DATA["arts"]) - 1:
                        time.sleep(TIME_BETWEEN_PROJECT_CHECKS)

                print(f"[AUTOMATION] Completed automated check. Checked {len(ARTS_DATA['arts'])} projects.")
            except Exception as e:
                print(f"[AUTOMATION] Error during automated check: {e}")
            finally:
                print(f"[AUTOMATION] Next check in {cooldown} seconds")
                time.sleep(cooldown)
        else:
            time.sleep(10)  # Sleep for a while before checking again


def sanitize():
    """
    Migrates api_image URLs from the old format (/files/s0/tiles/) to the new format (/tile/).
    """
    load_arts_data()
    old_pattern = re.compile(r'https://backend\.wplace\.live/files/s0/tiles/(\d+)/(\d+)\.png')
    changed = False
    for project, art in ARTS_DATA["arts"].items():
        url = art.get("api_image", "")
        new_url = old_pattern.sub(r'https://backend.wplace.live/tile/\1/\2.png', url)
        if new_url != url:
            ARTS_DATA["arts"][project]["api_image"] = new_url
            print(f"[SANITIZE] Migrated api_image for '{project}': {url} -> {new_url}")
            changed = True
    if changed:
        save_arts_data()


def main(args: list):
    # sanitize()
    if len(args) == 3 and args[1] == "--check":
        if args[2] == "all":
            return check_all_projects()
        else:
            return check_project(args[2])
    if len(args) == 1:
        from waitress import serve

        print(f"Starting server on http://{LISTEN_HOST}:{PORT} ...")
        try:
            threading.Thread(target=automated_check_loop, daemon=True).start()
            # X-Forwarded-* are handled by ProxyFix (and OnlyFromProxies), waitress must not strip them
            serve(app, host=LISTEN_HOST, port=PORT, threads=8, ident=None,
                  clear_untrusted_proxy_headers=TRUSTED_PROXIES == 0)
        except KeyboardInterrupt:
            print("Detected Ctrl + C")
        except Exception as e:
            print(f"Error: {e}")
    else:
        print("Usage:")
        print("  python main.py                         # Start the server")
        print("  python main.py --check all             # Check all projects for changes")
        print("  python main.py --check <project_name>  # Check a specific project for changes")


if __name__ == "__main__":
    main(sys.argv)
