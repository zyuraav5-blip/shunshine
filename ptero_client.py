"""
Wrapper tipis buat Pterodactyl Client API.
Dokumentasi resmi: https://api.ptero.sh
"""
import requests


class PteroClient:
    def __init__(self, panel_url: str, api_key: str, server_id: str):
        self.base = panel_url.rstrip("/") + "/api/client"
        self.server_id = server_id
        self.headers = {
            "Authorization": f"Bearer {api_key}",
            "Accept": "Application/vnd.pterodactyl.v1+json",
            "Content-Type": "application/json",
        }

    def _url(self, path=""):
        return f"{self.base}/servers/{self.server_id}{path}"

    # ---------------- Power & command ----------------
    def power(self, signal: str):
        """signal: start | stop | restart | kill"""
        r = requests.post(self._url("/power"), headers=self.headers,
                           json={"signal": signal}, timeout=15)
        return r.status_code in (200, 204)

    def send_command(self, command: str):
        r = requests.post(self._url("/command"), headers=self.headers,
                           json={"command": command}, timeout=15)
        return r.status_code in (200, 204)

    def get_resources(self):
        r = requests.get(self._url("/resources"), headers=self.headers, timeout=15)
        r.raise_for_status()
        return r.json()["attributes"]

    def get_websocket_credentials(self):
        r = requests.get(self._url("/websocket"), headers=self.headers, timeout=15)
        r.raise_for_status()
        data = r.json()["data"]
        return data["token"], data["socket"]

    # ---------------- Files ----------------
    def list_files(self, directory="/"):
        r = requests.get(self._url("/files/list"), headers=self.headers,
                          params={"directory": directory}, timeout=15)
        r.raise_for_status()
        return r.json()["data"]

    def delete_files(self, root: str, files: list):
        r = requests.post(self._url("/files/delete"), headers=self.headers,
                           json={"root": root, "files": files}, timeout=15)
        return r.status_code in (200, 204)

    def get_upload_url(self, directory="/"):
        r = requests.get(self._url("/files/upload"), headers=self.headers,
                          params={"directory": directory}, timeout=15)
        r.raise_for_status()
        return r.json()["data"]["url"]

    def upload_file(self, directory: str, filename: str, content: bytes):
        upload_url = self.get_upload_url(directory)
        files = {"files": (filename, content)}
        r = requests.post(upload_url, files=files, timeout=60)
        return r.status_code in (200, 204)
