import os
import zipfile
import requests

# the original biogeo.ucdavis.edu host no longer resolves; GADM serves the same
# 3.6 archives from geodata.ucdavis.edu now
data_url = "https://geodata.ucdavis.edu/gadm/gadm3.6/gadm36_gpkg.zip"

gadm_data = {
        "url": data_url,
        "version": "3.6",
        "reference": "GADM (2018) Database of Global Administrative Areas, version 3.6. https://gadm.org. HESTIA region ids are GADM 3.6 GIDs, so this is the boundary set to join against."
    }

def download_file(url, filename):
        try:
            print(f"Attempting to download from: {url}")
            with requests.get(url, stream=True, allow_redirects=True) as r:
                r.raise_for_status()
                total_size = int(r.headers.get('content-length', 0))
                print(f"File size to download: {total_size / (1024 * 1024):.2f} MB")

                with open(filename, 'wb') as f:
                    print(f"Saving content to: {os.path.abspath(f.name)}")

                    for chunk in r.iter_content(chunk_size=8192):

                        if chunk:
                            f.write(chunk)

        except requests.exceptions.RequestException as e:
            print(f"\n An error occurred during download: {e}")

        except Exception as e:
            print(f"\n An unexpected error occurred: {e}")

def get_gadm_data(url = gadm_data["url"]):
    gadm_archive = os.path.join("data", "inputs", "gadm_data", url.split("/")[-1])
    if not os.path.isfile(gadm_archive):
        print(f"Downloading GADM boundaries from {url}...")
        os.makedirs(os.path.dirname(gadm_archive), exist_ok=True)

        download_file(url, gadm_archive)
        # download_file swallows its exceptions, so check the archive actually
        # landed rather than failing with a confusing FileNotFoundError here
        if not os.path.isfile(gadm_archive):
            raise RuntimeError(f"GADM download failed - no archive at {gadm_archive}")
        with zipfile.ZipFile(gadm_archive, 'r') as zip_ref:
            zip_ref.extractall(os.path.dirname(gadm_archive))
    else:
        print("GADM boundaries already present - skipping download")

if __name__ == "__main__":
    get_gadm_data()
