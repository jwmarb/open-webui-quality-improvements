# OPTIONAL. Blackhole does not need a custom image: `python install.py` embeds the core
# package in every plugin, so the stock ghcr.io/open-webui/open-webui image works as is.
# This image is only needed with `python install.py --no-bundle` (INSTALL.md section 1);
# bundled plugins also run on it, their embedded core taking precedence over the pip copy.
#
# Open WebUI 0.12.3 with the Blackhole core package installed into its backend Python.
#
#   docker build -t open-webui-blackhole:0.12.3 .
#   docker run -d -p 3000:8080 -v open-webui:/app/backend/data --name open-webui open-webui-blackhole:0.12.3
#
# The four plugin files (filter.py, tool.py, action.py, event.py) still have to
# be added to the instance — either via `python install.py` or the Admin
# Panel (see INSTALL.md); this image only provides the package they import.
FROM ghcr.io/open-webui/open-webui:v0.12.3

COPY open_webui_blackhole /tmp/open_webui_blackhole
RUN pip install --no-cache-dir /tmp/open_webui_blackhole \
    && rm -rf /tmp/open_webui_blackhole \
    && python -c "import open_webui_blackhole; print('open_webui_blackhole', open_webui_blackhole.__version__)"
