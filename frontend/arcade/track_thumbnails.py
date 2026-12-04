"""Miniaturas de todas as pistas, preparadas antes de a grade ser aberta.

A geometria e buscada numa unica thread; os mapas e suas texturas sao montados
na thread do Arcade, um por chamada de ``step``, para nenhum quadro travar.
"""

from __future__ import annotations

from collections.abc import Callable
from math import ceil
from queue import Empty, SimpleQueue
from threading import Thread

from frontend.arcade.track_map import TrackMap

COLUMNS = 6
MARGIN = 24
GAP = 10
TOP = 582
LABEL_H = 22


def card_layout(count: int) -> tuple[tuple[float, float, float, float], ...]:
    """Cartoes da grade, em unidades de design 1280x720."""

    rows = max(4, ceil(count / COLUMNS))
    width = (1280 - 2 * MARGIN - (COLUMNS - 1) * GAP) / COLUMNS
    height = (TOP - MARGIN - (rows - 1) * GAP) / rows
    return tuple(
        (
            MARGIN + (index % COLUMNS) * (width + GAP),
            TOP - height - (index // COLUMNS) * (height + GAP),
            width,
            height,
        )
        for index in range(count)
    )


class TrackThumbnails:
    """Cache das miniaturas de um catalogo.

    ``maps`` e indexado pela posicao no catalogo; ``None`` indica que a
    geometria daquela pista falhou.
    """

    def __init__(self, tracks, loader: Callable[[str], object]) -> None:
        self.tracks = tuple(tracks)
        self.card_bounds = card_layout(len(self.tracks))
        self.maps: dict[int, TrackMap | None] = {}
        self._loader = loader
        self._results: SimpleQueue[tuple[int, object]] = SimpleQueue()
        self._thread: Thread | None = None
        self.retry()

    def retry(self) -> None:
        """Busque o que falta ou falhou, se nao houver busca em andamento."""

        # Respostas na fila ainda nao viraram mapa: pedi-las de novo faria cada
        # pista surgir duas vezes.
        busy = self._thread is not None and self._thread.is_alive()
        if busy or not self._results.empty():
            return
        missing = [i for i in range(len(self.tracks)) if self.maps.get(i) is None]
        for index in missing:
            self.maps.pop(index, None)
        if not missing:
            return

        def load() -> None:
            for index in missing:
                try:
                    payload = self._loader(self.tracks[index]["circuit_id"])
                except Exception:  # noqa: BLE001 - HTTP boundary
                    payload = None
                self._results.put((index, payload))

        self._thread = Thread(target=load, name="track-thumbnails", daemon=True)
        self._thread.start()

    def step(self) -> int | None:
        """Monte no maximo um mapa; devolve a posicao dele, se houve."""

        try:
            index, payload = self._results.get_nowait()
        except Empty:
            return None
        left, bottom, width, height = self.card_bounds[index]
        try:
            track_map = TrackMap(
                payload,
                (left + 2, bottom + LABEL_H, width - 4, height - LABEL_H - 2),
                padding=6,
                scale=0.25,
                service_radius=2,
            )
            track_map.prepare()
        except (ValueError, TypeError):
            track_map = None
        self.maps[index] = track_map
        return index
