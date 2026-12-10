#!/usr/bin/env bash
# A private Xvfb display for the in-game check, adapted from armor-hud-verify/_display.sh (headless
# backend only). The client renders off-screen, so the desktop stays usable and stray input cannot
# reach it.
#
# Requires: Xvfb, Mesa (llvmpipe). A window manager (openbox) is used when present.
set -u

HEADLESS_DISPLAY=""
HEADLESS_XVFB_PID=""
HEADLESS_WM_PID=""

display_requirements_ok() {
    local tool
    for tool in Xvfb python3; do
        command -v "$tool" >/dev/null || { echo "!! the in-game check needs '$tool'"; return 1; }
    done
}

# Picks a free display number so two runs (or a leftover server from a killed run) never share one.
display_start() {  # display_start <width> <height>
    local w="${1:-1280}" h="${2:-720}" n wm
    for n in $(seq 77 99); do
        [[ -e "/tmp/.X${n}-lock" ]] && continue
        Xvfb ":$n" -screen 0 "${w}x${h}x24" -nolisten tcp >/dev/null 2>&1 &
        HEADLESS_XVFB_PID=$!
        sleep 2
        kill -0 "$HEADLESS_XVFB_PID" 2>/dev/null || continue
        HEADLESS_DISPLAY=":$n"
        echo "   headless display $HEADLESS_DISPLAY (${w}x${h}, software GL)"
        # A window manager maps the client window normally and gives it focus.
        for wm in openbox jwm matchbox-window-manager fluxbox twm; do
            command -v "$wm" >/dev/null 2>&1 || continue
            DISPLAY="$HEADLESS_DISPLAY" "$wm" >/dev/null 2>&1 &
            HEADLESS_WM_PID=$!
            sleep 1
            echo "   window manager: $wm"
            break
        done
        return 0
    done
    echo "!! could not start Xvfb"
    return 1
}

display_stop() {
    [[ -n "$HEADLESS_WM_PID" ]] && kill "$HEADLESS_WM_PID" 2>/dev/null
    [[ -n "$HEADLESS_XVFB_PID" ]] && kill "$HEADLESS_XVFB_PID" 2>/dev/null
    HEADLESS_WM_PID=""; HEADLESS_XVFB_PID=""; HEADLESS_DISPLAY=""
    return 0
}

# Environment for the client launch.
#   LIBGL_ALWAYS_SOFTWARE: Xvfb has no hardware GLX; without it the client dies creating a context.
#   SDL_VIDEO_DRIVER=x11: 26.4's SDL3 would otherwise take any Wayland it can find.
#   SDL_VIDEO_FORCE_EGL: 26.4 replaced GLFW with SDL3 and asks for an sRGB-capable framebuffer,
#     which Debian's Xvfb offers no GLX visual for. Over EGL the same llvmpipe context comes up.
#     GLFW-era versions ignore it.
#   __GLX_VENDOR_LIBRARY_NAME=mesa: on a machine with the NVIDIA driver, glvnd would otherwise hand
#     the client NVIDIA's GLX, which has no business on a software display.
display_env() {
    printf 'DISPLAY=%s SDL_VIDEO_DRIVER=x11 LIBGL_ALWAYS_SOFTWARE=1 SDL_VIDEO_FORCE_EGL=1 __GLX_VENDOR_LIBRARY_NAME=mesa __GL_SYNC_TO_VBLANK=0 vblank_mode=0' "$HEADLESS_DISPLAY"
}
