"""Shared colors and weather presentation constants for the Arcade screens."""

from pathlib import Path

BACKGROUND_COLOR = (0, 0, 0)
#: Fundo das telas de menu (inicial e simulacoes salvas).
MENU_BACKGROUND_COLOR = (16, 22, 30)
# Fundo das previas de pista: azul-noite, na familia do fundo dos menus.
PREVIEW_BACKGROUND_COLOR = (19, 24, 32)
PANEL_COLOR = (24, 32, 48)
PANEL_BORDER_COLOR = (54, 67, 89)
PRIMARY_TEXT_COLOR = (244, 246, 250)
SECONDARY_TEXT_COLOR = (165, 176, 196)
ACCENT_COLOR = (225, 36, 54)
SUCCESS_COLOR = (70, 211, 142)
ERROR_COLOR = (255, 112, 112)

# Fictional car colors for the race-screen prototype (one red, one blue car).
CAR_COLOR_ONE = (225, 36, 54)
CAR_COLOR_TWO = (58, 134, 218)

# Road surface and grass for the fictional oval track prototype.
TRACK_SURFACE_COLOR = (255, 255, 255)
TRACK_EDGE_COLOR = (255, 255, 255)
GRASS_COLOR = (0, 0, 0)

# Weather condition labels (as in `configuration_state.WEATHER_OPTIONS`) mapped
# to the timeline color and to the icon drawn in the weather tab.
WEATHER_TIMELINE_COLORS = {
    "Seco": (244, 183, 64),
    "Chuva leve": (75, 142, 214),
    "Chuva intensa": (40, 82, 174),
}
WEATHER_ICON_PATHS = {
    "Seco": Path(__file__).with_name("assets") / "icons" / "weather-dry.png",
    "Chuva leve": Path(__file__).with_name("assets")
    / "icons"
    / "weather-light-rain.png",
    "Chuva intensa": Path(__file__).with_name("assets")
    / "icons"
    / "weather-heavy-rain.png",
}
