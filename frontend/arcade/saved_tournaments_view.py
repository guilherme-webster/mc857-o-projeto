"""Tela unica das simulacoes salvas: torneios e corridas avulsas.

Lista os dois tipos em ordem de data, com rolagem. Torneio: "Abrir" mostra o
resultado salvo, "Reexecutar" simula de novo com o grid salvo. Corrida: "Abrir"
mostra a corrida. Todo item pode ser renomeado ou excluido. Excluir pede um
segundo clique em "Confirmar"; renomear edita o nome na propria linha (Enter
grava, Esc cancela).

A tela e aberta pelo menu da ``ParametersView``, pelo resultado do torneio e
pela ``TrackView``; voltar retorna a quem a abriu.

So desenha e despacha: listar, abrir, renomear e excluir falam com o backend
numa thread, e o resultado volta pela fila para a thread do Arcade. Objetos
Arcade (``TrackView``, textos) so sao criados na thread do Arcade.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from queue import Empty, SimpleQueue
from threading import Thread

import arcade

from frontend.arcade import track_client
from frontend.arcade.button_text import fit_button_text
from frontend.arcade.canvas_fit import CanvasFit, make_canvas_camera
from frontend.arcade.driver_photos import load_driver_photos
from frontend.arcade.race_launcher import LaunchOutcome
from frontend.arcade.saved_tournaments import (
    HttpTournamentClient,
    plan_from_record,
    reopen,
    rerun_runner,
    session_from_outcome,
)
from frontend.arcade.screen_chrome import content_fit, draw_card, draw_header
from frontend.arcade.team_logos import load_team_logos
from frontend.arcade.theme import (
    ERROR_COLOR,
    MENU_BACKGROUND_COLOR,
    PRIMARY_TEXT_COLOR,
    SECONDARY_TEXT_COLOR,
)

_MENU_BG = MENU_BACKGROUND_COLOR
_ROW_BG = (30, 35, 46)
_BUTTON_BG = (45, 52, 66)
_BUTTON_HOVER = (70, 90, 115)
_PRIMARY_BG = (222, 8, 30)
_PRIMARY_HOVER = (250, 35, 55)
_DANGER_BG = (120, 40, 50)
_DANGER_HOVER = (160, 55, 65)
# Canvas de design: toda a geometria da tela usa estas medidas fixas, e a janela
# so recebe a escala uniforme de CanvasFit. E a mesma referencia das telas da
# pista e da grade, para que o layout nao dependa do tamanho da janela.
DESIGN_WIDTH = 1280
DESIGN_HEIGHT = 720
# Cada linha ocupa ROW_H, com ROW_GAP de espaco entre uma e outra.
ROW_H = 74
ROW_GAP = 8
# Distancia do topo da janela ate o topo da primeira linha.
LIST_TOP = 130
ACTION_W = 110
ACTION_GAP = 8
ACTION_H = 36
# Limite de caracteres das linhas de texto; o que passa disso e cortado.
_NAME_LIMIT = 60
_STAGES_LIMIT = 90
_NEW_NAME_LIMIT = 60
# Campo de renomear: teclas de edicao, e a repeticao propria delas (o SO nao
# repete de forma confiavel nas teclas que nao geram texto). A repeticao comeca
# devagar e acelera enquanto a tecla segura; sem eventos por _RENAME_HOLD_TIMEOUT
# segundos, a tecla e tratada como solta.
_RENAME_EDIT_KEYS = (
    arcade.key.BACKSPACE,
    arcade.key.DELETE,
    arcade.key.LEFT,
    arcade.key.RIGHT,
    arcade.key.HOME,
    arcade.key.END,
)
_RENAME_NAME_PAD = 16
_RENAME_REPEAT_DELAY = 0.4
_RENAME_REPEAT_START = 0.12
_RENAME_REPEAT_MIN = 0.03
_RENAME_REPEAT_ACCEL = 0.9
_RENAME_HOLD_TIMEOUT = 1.0
_TITLE_X = 214
_TOURNAMENT = "tournament"
_RACE = "race"
# Itens por pagina ao carregar a lista. Pequeno para a primeira pagina chegar
# logo; a tela cresce a cada pagina publicada, sem esperar a lista inteira.
_PAGE_SIZE = 8
_LABELS = (
    "‹  Voltar",
    "Atualizar",
    "Abrir",
    "Reexecutar",
    "Renomear",
    "Cancelar",
    "Excluir",
    "Confirmar",
)


class SavedTournamentsView(arcade.View):
    """Lista torneios e corridas salvos, com as acoes de cada tipo."""

    def __init__(
        self,
        return_view: arcade.View | None = None,
        lister: Callable[..., dict] = track_client.fetch_saved_tournaments,
        loader: Callable[[str], dict] = track_client.fetch_saved_tournament,
        reopener: Callable[[dict], LaunchOutcome] = reopen,
        rerunner: Callable[[dict], Callable[..., LaunchOutcome]] = (
            lambda record: rerun_runner(record, HttpTournamentClient())
        ),
        race_lister: Callable[..., dict] = track_client.fetch_saved_races,
        race_renamer: Callable[[str, str], dict] = track_client.rename_saved_race,
        race_deleter: Callable[[str], dict] = track_client.delete_saved_race,
        tournament_renamer: Callable[[str, str], dict] = track_client.rename_saved_tournament,
        tournament_deleter: Callable[[str], dict] = track_client.delete_saved_tournament,
    ) -> None:
        super().__init__()
        # Tamanho de design de cada texto (ver _apply_label_size). Precisa existir antes
        # de _set_rows, que preenche o registro ao criar as linhas.
        self._label_sizes: dict[arcade.Text, float] = {}
        self._return_view = return_view
        self._lister = lister
        self._loader = loader
        self._reopener = reopener
        self._rerunner = rerunner
        self._race_lister = race_lister
        self._race_renamer = race_renamer
        self._race_deleter = race_deleter
        self._tournament_renamer = tournament_renamer
        self._tournament_deleter = tournament_deleter
        self._tournaments: list[dict] = []
        self._races: list[dict] = []
        # Linhas ordenadas por data: (tipo, registro, textos). Os textos sao
        # montados uma vez por listagem; cada quadro so os reposiciona.
        self._rows: list[tuple[str, dict, tuple[arcade.Text, arcade.Text, arcade.Text]]] = []
        # Primeira linha visivel da lista (rolagem).
        self._scroll = 0
        # Arrasto do cursor da rolagem: (y do ponteiro, linha visivel) no inicio.
        self._scroll_drag: tuple[float, float] | None = None
        self._label_texts = {
            label: arcade.Text(
                label,
                0,
                0,
                PRIMARY_TEXT_COLOR,
                12,
                anchor_x="center",
                anchor_y="center",
            )
            for label in _LABELS
        }
        # Renomear: (tipo, id) da linha em edicao e o texto digitado. A linha
        # em edicao desenha este texto no lugar do nome.
        self._renaming: tuple[str, str] | None = None
        self._rename_buffer = ""
        self._edit_text = arcade.Text("", 0, 0, PRIMARY_TEXT_COLOR, 14, bold=True)
        # Cursor do campo de renomear: posicao, rolagem em pixels, piscada, a tecla
        # segurada e a area do nome desenhada no ultimo quadro (para o clique).
        self._rename_caret = 0
        self._rename_shift = 0.0
        self._rename_blink = 0.0
        self._rename_clock = 0.0
        self._rename_hold: int | None = None
        self._rename_hold_time = 0.0
        self._rename_next_repeat = 0.0
        self._rename_interval = _RENAME_REPEAT_START
        self._rename_last_event = 0.0
        self._rename_origin = 0.0
        self._rename_area: tuple[float, float, float, float] | None = None
        self._rename_measure = arcade.Text("", 0, 0, PRIMARY_TEXT_COLOR, 14, bold=True)
        # Excluir pede confirmacao: a primeira chave clicada fica pendente.
        self._pending_delete: str | None = None
        self._results: SimpleQueue[tuple[str, object]] = SimpleQueue()
        self._busy = False
        self._hover: str | None = None
        self._status = "Carregando as simulações salvas…"
        self._status_color = SECONDARY_TEXT_COLOR
        self._title = arcade.Text(
            "Corridas e torneios salvos",
            _TITLE_X,
            0,
            PRIMARY_TEXT_COLOR,
            24,
            bold=True,
            anchor_y="center",
        )
        self._subtitle = arcade.Text("", _TITLE_X, 0, SECONDARY_TEXT_COLOR, 12)
        self.refresh()

    # Acoes (chamadas pelos cliques; publicas para os testes) ---------------

    def refresh(self) -> None:
        # Zera a lista: as paginas recebidas durante o carregamento so acrescentam.
        self._tournaments = []
        self._races = []
        self._set_rows()
        self._run("list", self._load_listing)

    def open_saved(self, tournament_id: str) -> None:
        """Mostre o torneio com as corridas guardadas, sem simular."""

        self._run(
            "open",
            lambda progress: self._reopener(self._loader(tournament_id)),
            "Abrindo o torneio salvo…",
        )

    def rerun_saved(self, tournament_id: str) -> None:
        """Restaure o grid salvo e simule de novo cada etapa.

        So o registro e buscado fora da janela; a reexecucao em si roda na
        ``SimulationLoadingView`` (grid, etapa em foco, progresso por volta e
        abortar), a mesma de uma simulacao nova.
        """

        self._run(
            "rerun",
            lambda progress: self._loader(tournament_id),
            "Carregando o torneio salvo…",
        )

    def show_message(self, message: str, color) -> None:
        """Aviso da tela de carregamento ao voltar (abortou ou deu erro)."""

        self._set_status(message, color)

    def _start_rerun(self, record: dict) -> None:
        from frontend.arcade.simulation_loading_view import SimulationLoadingView

        try:
            plan = plan_from_record(record)
            runner = self._rerunner(record)
        except (KeyError, TypeError, ValueError) as error:
            self._set_status(f"Não foi possível reexecutar o torneio: {error}", ERROR_COLOR)
            return
        self.window.show_view(
            SimulationLoadingView(
                plan,
                runner,
                return_view=self,
                on_done=self._show_outcome,
                photo_loader=load_driver_photos,
                logo_loader=load_team_logos,
                # O grid que sera restaurado esta no registro; o grid atual do
                # backend ainda e outro ate o restore-grid rodar.
                grid_loader=lambda: record.get("grid"),
            )
        )

    def open_race(self, race_id: str) -> None:
        """Abra uma corrida salva; so os dados sao buscados fora da janela."""

        def work(progress):
            from frontend.arcade.track_view import saved_race_inputs

            return saved_race_inputs(race_id)

        self._run("race", work, "Abrindo a corrida salva…")

    def start_rename(self, kind: str, item_id: str) -> None:
        """Abra a linha para editar o nome, com o nome atual preenchido."""

        for row_kind, item, _texts in self._rows:
            if row_kind == kind and item["id"] == item_id:
                self._rename_buffer = str(item.get("name", ""))[:_NEW_NAME_LIMIT]
        self._renaming = (kind, item_id)
        # Cursor no fim do nome atual; sem tecla segurada nem rolagem anterior.
        self._rename_caret = len(self._rename_buffer)
        self._rename_shift = 0.0
        self._rename_blink = 0.0
        self._rename_hold = None
        self._pending_delete = None
        self._set_status("Digite o novo nome e tecle Enter (Esc cancela).", SECONDARY_TEXT_COLOR)

    def rename(self, kind: str, item_id: str, name: str) -> None:
        name = name.strip()
        self._renaming = None
        if not name:
            self._set_status("O nome não pode ficar vazio.", ERROR_COLOR)
            return
        renamer = self._race_renamer if kind == _RACE else self._tournament_renamer

        def work(progress):
            renamer(item_id, name)
            return {"kind": kind, "id": item_id, "name": name}

        self._run("renamed", work, "Renomeando…")

    def delete(self, kind: str, item_id: str) -> None:
        deleter = self._race_deleter if kind == _RACE else self._tournament_deleter
        self._pending_delete = None
        def work(progress):
            deleter(item_id)
            return {"kind": kind, "id": item_id}

        self._run("deleted", work, "Excluindo…")

    def _load_listing(self, progress) -> dict:
        """Torneios e corridas, em paginas. Se as corridas falharem, os torneios ainda aparecem.

        Cada pagina e publicada em ``self._results`` assim que chega, e a thread
        de desenho a acrescenta a lista. O retorno final traz a lista completa,
        que substitui a parcial com o mesmo conteudo.
        """

        tournaments = self._load_pages(self._lister, _TOURNAMENT)
        collected_races: list[dict] = []
        try:
            races = self._load_pages(self._race_lister, _RACE, collected_races)
            race_error = None
        except (OSError, RuntimeError, ValueError) as error:
            # Mantem as corridas das paginas que ja chegaram.
            races, race_error = collected_races, str(error)
        return {"tournaments": tournaments, "races": races, "race_error": race_error}

    def _load_pages(
        self, lister: Callable[..., dict], kind: str, collected: list[dict] | None = None
    ) -> list[dict]:
        """Le todas as paginas de ``lister``, publicando cada uma; ``collected`` recebe os itens."""

        items = collected if collected is not None else []
        offset = 0
        while True:
            page = lister(offset=offset, limit=_PAGE_SIZE)
            saved = list(page.get("saved", []))
            items.extend(saved)
            self._results.put(("page", {"kind": kind, "items": saved}))
            offset += len(saved)
            total = int(page.get("count", len(items)))
            # Pagina vazia ou total atingido: fim. Sem a checagem de pagina
            # vazia, um servidor que encolhe no meio da leitura faria o laco girar.
            if not saved or offset >= total:
                return items

    def _run(self, kind: str, work, message: str | None = None) -> None:
        if self._busy:
            self._set_status("Aguarde a operação em andamento…", SECONDARY_TEXT_COLOR)
            return
        self._busy = True
        if message:
            self._set_status(message, SECONDARY_TEXT_COLOR)
        results = self._results

        def target() -> None:
            try:
                payload = work(lambda text: results.put(("progress", text)))
            except (RuntimeError, OSError, ValueError, KeyError, TypeError) as error:
                # BackendError e RuntimeError; URLError e OSError; registro
                # malformado vira ValueError/KeyError/TypeError.
                results.put(("error", str(error)))
            else:
                results.put((kind, payload))

        Thread(target=target, name=f"saved-listing-{kind}", daemon=True).start()

    def on_update(self, delta_time: float) -> None:
        """Aplique, na thread do Arcade, o que a thread publicou."""

        self._tick_rename(delta_time)

        while True:
            try:
                kind, payload = self._results.get_nowait()
            except Empty:
                return
            if kind == "progress":
                self._set_status(str(payload), SECONDARY_TEXT_COLOR)
                continue
            if kind == "page":
                # Carregamento ainda em andamento: a operacao segue ocupada.
                self._apply_page(payload)
                loaded = len(self._tournaments) + len(self._races)
                self._set_status(f"Carregando… {loaded} item(ns)", SECONDARY_TEXT_COLOR)
                continue
            self._busy = False
            if kind == "error":
                self._set_status(f"Falha: {payload}", ERROR_COLOR)
            elif kind == "list":
                self._apply_listing(payload)
            elif kind == "race":
                self._show_race(payload)
            elif kind == "open":
                self._show_outcome(payload)
            elif kind == "rerun":
                self._start_rerun(payload)
            elif kind == "renamed":
                # Sem nova listagem: o nome ja foi trocado na lista local.
                self._apply_rename(payload)
                self._set_status("Nome atualizado.", SECONDARY_TEXT_COLOR)
            elif kind == "deleted":
                self._apply_delete(payload)
                self._set_status("Simulação excluída.", SECONDARY_TEXT_COLOR)
                self.refresh()
            return

    def _apply_rename(self, change: dict) -> None:
        """Mostra o novo nome ja na lista local, sem esperar a nova listagem."""

        if change["kind"] == _RACE:
            self._races = renamed_items(self._races, change["id"], change["name"])
        else:
            self._tournaments = renamed_items(self._tournaments, change["id"], change["name"])
        self._set_rows()

    def _apply_delete(self, change: dict) -> None:
        """Tira a linha excluida da lista local, sem esperar a nova listagem."""

        if change["kind"] == _RACE:
            self._races = without_item(self._races, change["id"])
        else:
            self._tournaments = without_item(self._tournaments, change["id"])
        self._set_rows()
        if self._renaming is not None and self._renaming[1] == change["id"]:
            self._renaming = None
        self._clamp_scroll()

    def _apply_page(self, page: dict) -> None:
        """Acrescenta uma pagina recebida durante o carregamento."""

        if page["kind"] == _RACE:
            self._races.extend(page["items"])
        else:
            self._tournaments.extend(page["items"])
        self._set_rows()

    def _apply_listing(self, payload: dict) -> None:
        self._tournaments = list(payload["tournaments"])
        self._races = list(payload["races"])
        self._set_rows()
        message = (
            f"{len(self._tournaments)} torneio(s) · {len(self._races)} corrida(s) · "
            "Reexecutar simula de novo com o grid salvo"
        )
        if payload.get("race_error"):
            message += f" · corridas indisponíveis: {payload['race_error']}"
            self._set_status(message, ERROR_COLOR)
        else:
            self._set_status(message, SECONDARY_TEXT_COLOR)

    def _show_race(self, inputs: tuple[dict, dict]) -> None:
        from frontend.arcade.track_view import TrackView

        track, race = inputs
        try:
            view = TrackView(track, race, list_view=self, saveable=False)
        except (KeyError, TypeError, ValueError) as error:
            self._set_status(f"Não foi possível abrir a corrida: {error}", ERROR_COLOR)
            return
        self.window.show_view(view)

    def _show_outcome(self, outcome: LaunchOutcome) -> None:
        from frontend.arcade.track_view import TrackView

        try:
            tournament = session_from_outcome(outcome)
            first = outcome.races[0]
            view = TrackView(
                first.track,
                first.race,
                notices=tournament.notices,
                tournament=tournament,
                stage_index=1,
                saveable=False,
            )
        except (KeyError, TypeError, ValueError) as error:
            self._set_status(f"Não foi possível exibir o torneio: {error}", ERROR_COLOR)
            return
        self.window.show_view(view)

    def _set_status(self, message: str, color) -> None:
        self._status = message
        self._status_color = color

    def _set_rows(self) -> None:
        """Recria as linhas a partir das listas locais.

        Cada recriacao gera textos novos. Os antigos saem do registro de tamanhos
        de design antes, para o registro nao guardar textos que ja nao aparecem.
        """

        for _kind, _item, texts in self._rows:
            for text in texts:
                self._label_sizes.pop(text, None)
        self._rows = _build_rows(self._tournaments, self._races)
        for _kind, _item, texts in self._rows:
            for text in texts:
                # Texto recem-criado ainda nao foi escalado: o tamanho atual e o de design.
                self._label_sizes[text] = text.font_size

    # Geometria e texto -------------------------------------------------------
    # Formas usam a camera de design. Textos sao rasterizados pela camera padrao
    # da janela (escalar glifos pela camera de design os deixaria borrados). Por
    # isso a posicao e o tamanho dos textos ficam em unidades de design, e
    # _draw_label os converte na hora de desenhar. Este bloco repete a mesma
    # ideia de grid_view.py e track_view.py.

    def _canvas_fit(self) -> CanvasFit:
        """Mapeamento atual entre o canvas de design e a janela.

        Recalculado a cada chamada, e so aritmetica: assim um redimensionamento
        nunca deixa uma escala antiga para o proximo evento de mouse ou quadro.
        """

        return content_fit(self.window.get_size())

    def _canvas_camera(self) -> arcade.Camera2D:
        """Camera que desenha formas em unidades de design, escaladas e centralizadas."""

        return make_canvas_camera(self._canvas_fit(), self.window)

    def _logical_pointer(self, x: float, y: float) -> tuple[float, float]:
        """Converte o ponteiro (unidades da janela) para unidades de design."""

        return self._canvas_fit().to_logical(x, y)

    def _apply_label_size(self, text: arcade.Text, size: float | None = None) -> None:
        """Aplica ao texto o tamanho de design na escala atual da janela.

        ``size`` redefine o tamanho de design (ajustes de fonte). Sem ele, vale o
        ultimo tamanho registrado; um texto novo usa o tamanho da criacao. A fonte
        so e trocada quando muda, porque cada troca refaz o layout do texto.
        """

        fit = self._canvas_fit()
        if size is not None:
            self._label_sizes[text] = size
        design = self._label_sizes.setdefault(text, text.font_size)
        target = design * fit.scale
        if abs(text.font_size - target) > 1e-6:
            text.font_size = target

    def _label_width(self, text: arcade.Text) -> float:
        """Largura do texto em unidades de design, medida na escala da janela.

        Medir na escala em que o texto e desenhado evita divergir do que aparece
        na tela. Dividir pela escala devolve o valor ao espaco de design do layout.
        """

        self._apply_label_size(text)
        return text.content_width / self._canvas_fit().scale

    def _fit_label(self, text: arcade.Text, max_width: float, base_size: float) -> None:
        """Reduz a fonte de ``text`` para caber em ``max_width`` (design).

        ``fit_button_text`` define a fonte em tamanho de design antes de medir, e
        por isso a medida ja esta em design. O tamanho final vira o tamanho de
        design do texto, para que _draw_label continue a escala-lo.
        """

        fit_button_text(text, max_width, base_size)
        self._apply_label_size(text, text.font_size)

    def _draw_label(self, text: arcade.Text, x: float, y: float) -> None:
        """Desenha ``text`` em (x, y) de design, rasterizado na escala da janela.

        Um texto desenhado pela camera escalada sairia borrado, entao a posicao
        e o tamanho viram unidades da janela e o desenho usa a camera padrao. Ao
        sair dela, a camera de design e restaurada. As ancoragens do texto
        (anchor_x/anchor_y) continuam valendo.
        """

        self._apply_label_size(text)
        text.x, text.y = self._canvas_fit().to_window(x, y)
        # Ativar uma camera zera a tesoura (scissor) do Arcade. O recorte pedido por
        # quem chama (area do nome em renomeacao) e reaplicado depois da ativacao,
        # senao o texto sairia da area recortada.
        clip = self.window.ctx.scissor
        with self.window.default_camera.activate():
            self.window.ctx.scissor = clip
            text.draw()
        # Sair do bloco restaura a camera do canvas, que tambem zera a tesoura. Sem
        # esta volta, o proximo texto recortado nao acharia o recorte anterior.
        self.window.ctx.scissor = clip

    def _scissor_rect(
        self,
        left: float,
        bottom: float,
        width: float,
        height: float,
        previous: tuple[int, int, int, int] | None,
    ) -> tuple[int, int, int, int]:
        """Retangulo de design em pixels do framebuffer, dentro de ``previous``.

        A tesoura do OpenGL usa pixels do framebuffer. O retangulo de design vira
        unidades da janela (fit.to_window) e depois pixels (fator do monitor). Ao
        aninhar recortes, intersecta com o anterior para o texto nao sair de uma
        area ja recortada. Os cantos sao limitados a zero.
        """

        fit = self._canvas_fit()
        # Unidades da janela: o setter ``ctx.scissor`` do Arcade ja multiplica pelo
        # fator do monitor. Multiplicar aqui tambem aplicava a escala duas vezes.
        x0, y0 = fit.to_window(left, bottom)
        x1, y1 = fit.to_window(left + width, bottom + height)
        x0, y0 = int(x0), int(y0)
        x1, y1 = int(x1), int(y1)
        if previous is not None:
            prev_x, prev_y, prev_w, prev_h = previous
            x0, y0 = max(x0, prev_x), max(y0, prev_y)
            x1, y1 = min(x1, prev_x + prev_w), min(y1, prev_y + prev_h)
        x0, y0 = max(0, x0), max(0, y0)
        return (x0, y0, max(0, x1 - x0), max(0, y1 - y0))

    def _draw_clipped(
        self,
        text: arcade.Text,
        x: float,
        y: float,
        box: tuple[float, float, float, float],
    ) -> None:
        """Desenha ``text`` em (x, y) de design, recortado a ``box`` de design.

        ``box`` e (esquerda, base, largura, altura) em unidades de design. O
        recorte anterior e restaurado depois, assim o recorte de quem chamou
        continua valendo.
        """

        previous = self.window.ctx.scissor
        self.window.ctx.scissor = self._scissor_rect(*box, previous)
        try:
            self._draw_label(text, x, y)
        finally:
            self.window.ctx.scissor = previous

    # Layout e rolagem --------------------------------------------------------

    def _visible_slots(self) -> int:
        """Linhas inteiras que cabem entre o topo da lista e a margem inferior."""

        room = DESIGN_HEIGHT - LIST_TOP - (ROW_H - ROW_GAP) - 24
        return max(1, int(room // ROW_H) + 1)

    def _clamp_scroll(self) -> None:
        self._scroll = min(max(self._scroll, 0), max(0, len(self._rows) - self._visible_slots()))

    def _row_rect(self, index: int) -> tuple[int, int, int, int]:
        """Retangulo da linha ``index``; a primeira visivel e a de ``self._scroll``."""

        top = DESIGN_HEIGHT - LIST_TOP - (index - self._scroll) * ROW_H
        height = ROW_H - ROW_GAP
        return 40, top - height, DESIGN_WIDTH - 80, height

    def _visible_indices(self) -> list[int]:
        self._clamp_scroll()
        indices = []
        for index in range(self._scroll, len(self._rows)):
            _left, bottom, _width, _height = self._row_rect(index)
            if bottom < 24:
                break
            indices.append(index)
        return indices

    def _scrollbar_geometry(self) -> tuple[float, float, float, float, int] | None:
        """Geometria do trilho: (topo, base, altura do cursor, curso do cursor, rolagem
        maxima). None quando todas as linhas cabem. Desenho e arrasto usam esta conta."""

        total = len(self._rows)
        visible = len(self._visible_indices())
        if total <= visible:
            return None
        top, bottom = DESIGN_HEIGHT - LIST_TOP, 24
        track_h = top - bottom
        thumb_h = max(track_h * visible / total, 24)
        return top, bottom, thumb_h, track_h - thumb_h, total - visible

    def _start_scroll_drag(self, x: float, y: float) -> bool:
        """Inicia o arrasto se o clique cair no trilho da lista (ponteiro em design)."""

        geometry = self._scrollbar_geometry()
        if geometry is None:
            return False
        top, bottom = geometry[0], geometry[1]
        # Trilho de 4 px em DESIGN_WIDTH - 30; a faixa de clique aceita 4 px de folga.
        track_x = DESIGN_WIDTH - 30
        if not (track_x - 4 <= x <= track_x + 8 and bottom <= y <= top):
            return False
        self._scroll_drag = (y, self._scroll)
        return True

    def _draw_scrollbar(self) -> None:
        """Trilho a direita da lista; so aparece quando ha linhas ocultas."""

        geometry = self._scrollbar_geometry()
        if geometry is None:
            return
        top, bottom, thumb_h, travel, max_scroll = geometry
        track_x = DESIGN_WIDTH - 30
        draw_card(track_x, bottom, 4, top - bottom, _BUTTON_BG)
        thumb_top = top - travel * self._scroll / max_scroll
        draw_card(
            track_x, thumb_top - thumb_h, 4, thumb_h, SECONDARY_TEXT_COLOR
        )

    def _action_keys(self, kind: str, item: dict) -> list[str]:
        """Chaves das acoes de uma linha, da direita para a esquerda."""

        item_id = item["id"]
        keys = [f"delete:{kind}:{item_id}", f"rename:{kind}:{item_id}"]
        if kind == _RACE:
            keys.append(f"race:{item_id}")
        else:
            keys += [f"rerun:{item_id}", f"open:{item_id}"]
        return keys

    def _button_rects(self) -> dict[str, tuple[int, int, int, int]]:
        height = DESIGN_HEIGHT
        width = DESIGN_WIDTH
        rects = {
            "back": (40, height - 84, 140, 40),
            "refresh": (width - 40 - 140, height - 84, 140, 40),
        }
        for index in self._visible_indices():
            kind, item, _texts = self._rows[index]
            left, bottom, row_width, row_height = self._row_rect(index)
            button_y = bottom + (row_height - ACTION_H) // 2
            right = left + row_width - 16
            for key in self._action_keys(kind, item):
                rects[key] = (right - ACTION_W, button_y, ACTION_W, ACTION_H)
                right -= ACTION_W + ACTION_GAP
        return rects

    def _button_style(self, key: str) -> tuple[str, str]:
        """(rotulo, estilo) de um botao: estilo e "primary", "danger" ou "plain"."""

        if key == "back":
            return "‹  Voltar", "plain"
        if key == "refresh":
            return "Atualizar", "plain"
        verb, _, rest = key.partition(":")
        if verb == "delete":
            if self._pending_delete == key:
                return "Confirmar", "danger"
            return "Excluir", "danger"
        if verb == "rename":
            kind, _, item_id = rest.partition(":")
            if self._renaming == (kind, item_id):
                return "Cancelar", "plain"
            return "Renomear", "plain"
        if verb == "rerun":
            return "Reexecutar", "primary"
        return "Abrir", "plain"

    # Eventos -------------------------------------------------------------------

    def on_show_view(self) -> None:
        arcade.set_background_color(_MENU_BG)

    def on_mouse_motion(self, x, y, dx, dy) -> None:
        x, y = self._logical_pointer(x, y)
        self._hover = next(
            (key for key, rect in self._button_rects().items() if _inside(x, y, rect)),
            None,
        )

    def on_mouse_scroll(self, x, y, scroll_x: float, scroll_y: float) -> None:
        """Roda do mouse rola uma linha por passo."""

        self._scroll += -1 if scroll_y > 0 else 1 if scroll_y < 0 else 0
        self._clamp_scroll()

    def on_mouse_drag(self, x, y, dx, dy, buttons, modifiers) -> None:
        if self._scroll_drag is None:
            return
        _x, y = self._logical_pointer(x, y)
        geometry = self._scrollbar_geometry()
        if geometry is None or geometry[3] <= 0:
            return
        travel, max_scroll = geometry[3], geometry[4]
        start, start_scroll = self._scroll_drag
        # Arrastar o cursor para baixo (y decrescendo) rola a lista para baixo.
        self._scroll = round(start_scroll - (y - start) * max_scroll / travel)
        self._clamp_scroll()

    def on_mouse_release(self, x, y, button, modifiers) -> None:
        self._scroll_drag = None

    def on_mouse_press(self, x, y, button, modifiers) -> None:
        x, y = self._logical_pointer(x, y)
        # Clique no nome em edicao posiciona o cursor (sem acionar os botoes da linha).
        if self._renaming is not None and self._rename_area is not None:
            area_left, area_bottom, area_w, area_h = self._rename_area
            if _inside(x, y, (area_left, area_bottom, area_w, area_h)):
                self._rename_caret = self._rename_index_at(x)
                self._rename_blink = 0.0
                self._rename_hold = None
                return
        if button == arcade.MOUSE_BUTTON_LEFT and self._start_scroll_drag(x, y):
            return
        for key, rect in self._button_rects().items():
            if not _inside(x, y, rect):
                continue
            # Qualquer clique cancela a confirmacao de exclusao pendente.
            pending, self._pending_delete = self._pending_delete, None
            if key == "back":
                self._go_back()
            elif key == "refresh":
                self.refresh()
            elif key.startswith("delete:"):
                kind, item_id = key.split(":", 2)[1:]
                if pending == key:
                    self.delete(kind, item_id)
                else:
                    self._pending_delete = key
                    self._set_status(
                        "Clique de novo em Confirmar para excluir.", ERROR_COLOR
                    )
            elif key.startswith("rename:"):
                kind, item_id = key.split(":", 2)[1:]
                if self._renaming == (kind, item_id):
                    self._renaming = None
                else:
                    self.start_rename(kind, item_id)
            elif key.startswith("open:"):
                self.open_saved(key.split(":", 1)[1])
            elif key.startswith("rerun:"):
                self.rerun_saved(key.split(":", 1)[1])
            elif key.startswith("race:"):
                self.open_race(key.split(":", 1)[1])
            return

    def on_text(self, text: str) -> None:
        """Digitacao do novo nome, so enquanto uma linha esta em renomeacao."""

        if self._renaming is None:
            return
        printable = "".join(char for char in text if char.isprintable())
        buffer = self._rename_buffer
        caret = min(self._rename_caret, len(buffer))
        chunk = printable[: max(0, _NEW_NAME_LIMIT - len(buffer))]
        self._rename_buffer = buffer[:caret] + chunk + buffer[caret:]
        self._rename_caret = caret + len(chunk)
        self._rename_blink = 0.0

    # -- renomear: cursor, clique, rolagem e repeticao de teclas ----------------

    def _rename_px(self, text: str) -> float:
        """Largura em unidades de design de ``text`` na fonte do campo de renomear."""

        self._rename_measure.text = text
        return self._label_width(self._rename_measure)

    def _rename_index_at(self, x: float) -> int:
        """Indice do cursor mais proximo do clique em ``x`` (unidades de design)."""

        target = x - self._rename_origin + self._rename_shift
        best, best_distance = 0, float("inf")
        for index in range(len(self._rename_buffer) + 1):
            distance = abs(self._rename_px(self._rename_buffer[:index]) - target)
            if distance < best_distance:
                best, best_distance = index, distance
        return best

    def _rename_edit(self, symbol: int) -> None:
        """Aplica uma tecla de edicao no nome em renomeacao, na posicao do cursor."""

        text = self._rename_buffer
        caret = min(self._rename_caret, len(text))
        if symbol == arcade.key.BACKSPACE and caret > 0:
            text = text[: caret - 1] + text[caret:]
            caret -= 1
        elif symbol == arcade.key.DELETE and caret < len(text):
            text = text[:caret] + text[caret + 1 :]
        elif symbol == arcade.key.LEFT:
            caret = max(0, caret - 1)
        elif symbol == arcade.key.RIGHT:
            caret = min(len(text), caret + 1)
        elif symbol == arcade.key.HOME:
            caret = 0
        elif symbol == arcade.key.END:
            caret = len(text)
        self._rename_buffer = text
        self._rename_caret = caret
        self._rename_blink = 0.0

    def _tick_rename(self, delta_time: float) -> None:
        """Piscada do cursor e repeticao da tecla segurada no campo de renomear."""

        self._rename_blink += delta_time
        self._rename_clock += delta_time
        if self._rename_hold is None or self._renaming is None:
            return
        if self._rename_clock - self._rename_last_event > _RENAME_HOLD_TIMEOUT:
            self._rename_hold = None
            return
        self._rename_hold_time += delta_time
        while self._rename_hold_time >= self._rename_next_repeat:
            self._rename_edit(self._rename_hold)
            self._rename_interval = max(
                _RENAME_REPEAT_MIN, self._rename_interval * _RENAME_REPEAT_ACCEL
            )
            self._rename_next_repeat += self._rename_interval

    def _draw_rename_text(
        self, left: float, bottom: float, width: float, row_height: float, actions: int
    ) -> None:
        """Nome em edicao com cursor; o texto rola para o cursor e fica dentro da area.

        A area vai do nome ate os botoes da linha, e o desenho e recortado a ela.
        """

        text = self._rename_buffer
        self._rename_caret = min(self._rename_caret, len(text))
        area_left = left + _RENAME_NAME_PAD
        area_right = left + width - _RENAME_NAME_PAD - actions * (ACTION_W + ACTION_GAP) - 12
        area_w = max(0.0, area_right - area_left)
        caret_px = self._rename_px(text[: self._rename_caret])
        full_px = self._rename_px(text)
        shift = self._rename_shift
        if caret_px - shift > area_w:
            shift = caret_px - area_w
        if caret_px - shift < 0:
            shift = caret_px
        shift = min(max(0.0, shift), max(0.0, full_px - area_w))
        self._rename_shift = shift
        self._rename_origin = area_left
        self._rename_area = (area_left, bottom, area_w, row_height)
        baseline = bottom + row_height - 24
        label = self._edit_text
        label.text = text
        # O texto e recortado a area do nome. O cursor fica sempre dentro dela
        # (shift o mantem entre 0 e area_w), por isso nao precisa de recorte.
        self._draw_clipped(
            label, area_left - shift, baseline, (area_left, bottom, area_w, row_height)
        )
        if (self._rename_blink % 1.0) < 0.55:
            cx = area_left - shift + caret_px
            arcade.draw_line(cx, baseline - 3, cx, baseline + 14, PRIMARY_TEXT_COLOR, 1.5)

    def on_key_release(self, symbol: int, modifiers: int) -> None:
        if symbol == self._rename_hold:
            self._rename_hold = None

    def on_key_press(self, symbol: int, modifiers: int) -> None:
        if self._renaming is not None:
            if symbol in _RENAME_EDIT_KEYS:
                # Repeticoes do SO chegam como eventos da mesma tecla: so atualizam o
                # instante do evento; a repeticao propria cuida do resto.
                if symbol == self._rename_hold:
                    self._rename_last_event = self._rename_clock
                    return
                self._rename_hold = symbol
                self._rename_last_event = self._rename_clock
                self._rename_hold_time = 0.0
                self._rename_next_repeat = _RENAME_REPEAT_DELAY
                self._rename_interval = _RENAME_REPEAT_START
                self._rename_edit(symbol)
            elif symbol in (arcade.key.ENTER, arcade.key.RETURN):
                kind, item_id = self._renaming
                self.rename(kind, item_id, self._rename_buffer)
            elif symbol == arcade.key.ESCAPE:
                self._renaming = None
                self._set_status("Renomear cancelado.", SECONDARY_TEXT_COLOR)
            return
        if symbol == arcade.key.R:
            self.refresh()
        elif symbol == arcade.key.ESCAPE:
            self._go_back()
        elif symbol == arcade.key.UP:
            self._scroll -= 1
            self._clamp_scroll()
        elif symbol == arcade.key.DOWN:
            self._scroll += 1
            self._clamp_scroll()

    def _go_back(self) -> None:
        if self._return_view is not None:
            self.window.show_view(self._return_view)
            return
        from frontend.arcade.parameters_view import (
            ParametersView,
            backend_simulation_runner,
        )

        self.window.show_view(
            ParametersView(simulation_runner=backend_simulation_runner)
        )

    def on_draw(self) -> None:
        """Desenha o quadro no canvas de design.

        Formas (fundos, trilhos, botoes) ficam na camera de design. Textos passam
        por ``_draw_label``, que os desenha na camera padrao para continuarem nitidos.
        """

        self.clear(color=MENU_BACKGROUND_COLOR)
        self._rename_area = None
        with self._canvas_camera().activate():
            draw_header(self.window, 190, DESIGN_HEIGHT - 64)
            # Cabecalho: titulo e status, em unidades de design.
            self._draw_label(self._title, _TITLE_X, DESIGN_HEIGHT - 64)
            self._subtitle.text = self._status
            self._subtitle.color = self._status_color
            self._draw_label(self._subtitle, _TITLE_X, DESIGN_HEIGHT - 102)

            for index in self._visible_indices():
                kind, item, (name, stages, details) = self._rows[index]
                left, bottom, width, row_height = self._row_rect(index)
                draw_card(left, bottom, width, row_height, _ROW_BG)
                if self._renaming == (kind, item["id"]):
                    self._draw_rename_text(
                        left, bottom, width, row_height, len(self._action_keys(kind, item))
                    )
                else:
                    self._draw_label(name, left + 16, bottom + row_height - 24)
                self._draw_label(stages, left + 16, bottom + row_height - 42)
                self._draw_label(details, left + 16, bottom + 8)

            self._draw_scrollbar()
            for key, (left, bottom, width, button_height) in self._button_rects().items():
                label, style = self._button_style(key)
                hover = self._hover == key
                if style == "primary":
                    background = _PRIMARY_HOVER if hover else _PRIMARY_BG
                elif style == "danger":
                    background = _DANGER_HOVER if hover else _DANGER_BG
                else:
                    background = _BUTTON_HOVER if hover else _BUTTON_BG
                draw_card(
                    left, bottom, width, button_height, background
                )
                text = self._label_texts[label]
                self._fit_label(text, width - 12, 12)
                self._draw_label(text, left + width / 2, bottom + button_height / 2)


def row_lines(kind: str, item: dict) -> tuple[str, str, str]:
    """Nome, linha de pistas e linha de detalhes de uma simulacao salva.

    Mostra o nome das pistas, nunca so o id do circuito. Registros antigos sem
    nome de pista caem no id, para a linha nao ficar vazia.
    """

    name = _clip(str(item.get("name") or item.get("id", "")), _NAME_LIMIT)
    when = _saved_label(str(item.get("saved_at", "")))
    if kind == _TOURNAMENT:
        names = item.get("stage_names") or item.get("circuits") or []
        stages = "Pistas: " + " · ".join(str(value) for value in names)
        details = (
            f"Torneio · {item.get('stage_count', '?')} etapa(s) · "
            f"{item.get('car_count', '?')} carros · salvo em {when}"
        )
    else:
        track = item.get("track_name") or item.get("track_id") or "-"
        stages = f"Pista: {track}"
        details = (
            f"Corrida · {item.get('total_laps') or '?'} voltas · "
            f"{item.get('car_count') or '?'} carros · salvo em {when}"
        )
    return name, _clip(stages, _STAGES_LIMIT), details


def _build_rows(
    tournaments: list[dict], races: list[dict]
) -> list[tuple[str, dict, tuple[arcade.Text, arcade.Text, arcade.Text]]]:
    entries = [(_TOURNAMENT, item) for item in tournaments]
    entries += [(_RACE, item) for item in races]
    entries.sort(key=lambda entry: str(entry[1].get("saved_at", "")), reverse=True)
    rows = []
    for kind, item in entries:
        name, stages, details = row_lines(kind, item)
        rows.append(
            (
                kind,
                item,
                (
                    arcade.Text(name, 0, 0, PRIMARY_TEXT_COLOR, 14, bold=True),
                    arcade.Text(stages, 0, 0, SECONDARY_TEXT_COLOR, 11),
                    arcade.Text(details, 0, 0, SECONDARY_TEXT_COLOR, 10),
                ),
            )
        )
    return rows


def renamed_items(items: list[dict], item_id: str, name: str) -> list[dict]:
    """Copia da lista com o nome do item ``item_id`` trocado."""

    return [{**item, "name": name} if item.get("id") == item_id else item for item in items]


def without_item(items: list[dict], item_id: str) -> list[dict]:
    """Copia da lista sem o item ``item_id``."""

    return [item for item in items if item.get("id") != item_id]


def _saved_label(saved_at: str) -> str:
    """Data e hora locais, como ``07/11/2026 15:34``; sem parse, o texto cru."""

    try:
        moment = datetime.fromisoformat(saved_at).astimezone()
    except ValueError:
        return saved_at[:16].replace("T", " ")
    return moment.strftime("%d/%m/%Y %H:%M")


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _inside(x: float, y: float, rect: tuple[int, int, int, int]) -> bool:
    left, bottom, width, height = rect
    return left <= x <= left + width and bottom <= y <= bottom + height
