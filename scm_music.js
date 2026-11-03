(() => {
  "use strict";

  const telegram = window.Telegram?.WebApp || null;
  const byId = id => document.getElementById(id);
  const audio = byId("musicAudio");
  const root = byId("mainApp");
  const state = { tracks: [], current: -1, playing: false, shuffle: false,
                  repeat: false, filter: "Все", query: "", view: "home",
                  catalogLoadedAt: 0, loading: false };
  let toastTimer = null;

  const GENRE_ICONS = { "Классика": "♬", "J-Pop": "✦", "Рок": "⚡", "Караоке": "🎙" };
  const GENRE_CLASS = { "Классика": "classical", "J-Pop": "jpop", "Рок": "rock", "Караоке": "karaoke" };

  function toast(message) {
    const el = byId("toast");
    el.textContent = message;
    el.hidden = false;
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.hidden = true; }, 4000);
  }

  function blocked(message) {
    root.hidden = true;
    byId("bottomDock").hidden = true;
    byId("errorText").textContent = message;
    byId("errorScreen").hidden = false;
    audio.pause();
    audio.removeAttribute("src");
    audio.load();
  }

  function timeLabel(seconds) {
    if (!Number.isFinite(seconds) || seconds < 0) return "0:00";
    const n = Math.floor(seconds);
    return Math.floor(n / 60) + ":" + String(n % 60).padStart(2, "0");
  }

  function selected() {
    return state.current < 0 ? null : state.tracks[state.current] || null;
  }

  function markPlayback() {
    state.playing = !audio.paused && Boolean(selected());
    byId("playButton").textContent = state.playing ? "Ⅱ" : "▶";
    byId("miniPlayButton").textContent = state.playing ? "Ⅱ" : "▶";
    byId("playButton").setAttribute("aria-label", state.playing ? "Пауза" : "Воспроизвести");
    byId("miniPlayButton").setAttribute("aria-label", state.playing ? "Пауза" : "Воспроизвести");
    byId("spinningRecord").classList.toggle("playing", state.playing);
    document.querySelectorAll(".song-row").forEach(row => {
      row.classList.toggle("active", row.dataset.id === selected()?.id);
      const play = row.querySelector(".song-play");
      if (play) play.textContent = row.dataset.id === selected()?.id && state.playing ? "Ⅱ" : "▶";
    });
  }

  function reflectSong() {
    const song = selected();
    byId("currentTitle").textContent = song?.title || "Выбери композицию";
    byId("currentArtist").textContent = song?.artist || "Музыка появится после выбора";
    byId("currentGenre").textContent = song ? song.genre + " · AI MUSIC" : "КАТАЛОГ ИИ-МУЗЫКИ";
    byId("timeCurrent").textContent = "0:00";
    byId("timeDuration").textContent = timeLabel(song?.duration || 0);
    byId("progress").value = "0";
    byId("progress").style.setProperty("--played", "0%");
    byId("progress").disabled = !song;
    for (const id of ["playButton", "prevButton", "nextButton"]) byId(id).disabled = state.tracks.length === 0;
    byId("miniPlayer").hidden = !song;
    byId("miniTitle").textContent = song?.title || "SCM MUSIC";
    byId("miniArtist").textContent = song?.artist || "ИИ-музыка";
    markPlayback();
  }

  function openSong(index) {
    if (!Number.isInteger(index) || index < 0 || index >= state.tracks.length) return;
    const song = state.tracks[index];
    if (!song || !song.url || !song.url.startsWith("https://carf-coder.github.io/keynata-commons/release/tracks/")) {
      toast("Недопустимый источник аудио");
      return;
    }
    if (index !== state.current) {
      state.current = index;
      audio.pause();
      audio.src = song.url;
      audio.load();
      reflectSong();
      markPlayback();
    }
    startPlayback();
  }

  function startPlayback() {
    if (!selected() && state.tracks.length) {
      openSong(0);
      return;
    }
    if (!selected()) return;
    const pending = audio.play();
    if (pending && typeof pending.catch === "function") {
      pending.catch(() => {
        markPlayback();
        toast("Не удалось начать воспроизведение. Проверь интернет и попробуй ещё раз.");
      });
    }
  }

  function togglePlayback() {
    if (!selected()) {
      if (state.tracks.length) openSong(0);
      return;
    }
    if (audio.paused) startPlayback(); else audio.pause();
  }

  function moveSong(step, automatic = false) {
    if (!state.tracks.length) return;
    if (automatic && state.repeat) {
      audio.currentTime = 0;
      startPlayback();
      return;
    }
    let index;
    if (state.shuffle && state.tracks.length > 1) {
      index = state.current;
      while (index === state.current) index = Math.floor(Math.random() * state.tracks.length);
    } else {
      index = (state.current + step + state.tracks.length) % state.tracks.length;
    }
    openSong(index);
  }

  function trackRow(song) {
    const index = state.tracks.indexOf(song);
    const row = document.createElement("button");
    row.type = "button";
    row.className = "song-row";
    row.dataset.id = song.id;
    row.setAttribute("aria-label", "Слушать " + song.title);

    const cover = document.createElement("span");
    cover.className = "song-cover " + (GENRE_CLASS[song.genre] || "");
    cover.textContent = GENRE_ICONS[song.genre] || "♫";

    const info = document.createElement("span");
    info.className = "song-info";
    const title = document.createElement("span");
    title.className = "song-title";
    title.textContent = song.title;
    const artist = document.createElement("span");
    artist.className = "song-artist";
    artist.textContent = song.genre + " · Keynata Commons";
    info.append(title, artist);

    const end = document.createElement("span");
    end.className = "song-end";
    const time = document.createElement("span");
    time.className = "song-time";
    time.textContent = timeLabel(song.duration);
    const play = document.createElement("span");
    play.className = "song-play";
    play.textContent = "▶";
    end.append(time, play);
    row.append(cover, info, end);
    row.addEventListener("click", () => {
      if (state.current === index) togglePlayback(); else openSong(index);
    });
    return row;
  }

  function listInto(target, songs, empty) {
    target.replaceChildren();
    if (!songs.length) {
      const hint = document.createElement("div");
      hint.className = "skeleton-row";
      hint.textContent = empty;
      target.append(hint);
      return;
    }
    const fragment = document.createDocumentFragment();
    songs.forEach(song => fragment.append(trackRow(song)));
    target.append(fragment);
    markPlayback();
  }

  function renderRecent() {
    listInto(byId("recentTracks"), state.tracks.slice(0, 6), "Каталог пока пуст.");
  }

  function categories() {
    return ["Все", ...new Set(state.tracks.map(t => t.genre))];
  }

  function renderFilters() {
    const root = byId("genreFilters");
    root.replaceChildren();
    categories().forEach(genre => {
      const chip = document.createElement("button");
      chip.className = "filter-chip" + (state.filter === genre ? " active" : "");
      chip.type = "button";
      chip.textContent = genre;
      chip.setAttribute("aria-pressed", state.filter === genre ? "true" : "false");
      chip.addEventListener("click", () => {
        state.filter = genre;
        renderFilters();
        renderCatalog();
      });
      root.append(chip);
    });
  }

  function renderCatalog() {
    const text = state.query.toLocaleLowerCase("ru");
    const matching = state.tracks.filter(song =>
      (state.filter === "Все" || song.genre === state.filter) &&
      (!text || (song.title + " " + song.artist + " " + song.genre)
        .toLocaleLowerCase("ru").includes(text))
    );
    listInto(byId("catalogTracks"), matching, "По этому запросу музыки пока нет.");
    byId("resultsCount").textContent = matching.length + " композиций";
  }

  function view(name) {
    state.view = name;
    document.querySelectorAll(".view").forEach(el => el.classList.toggle("active", el.dataset.view === name));
    document.querySelectorAll(".tab").forEach(el => {
      const on = el.dataset.tab === name;
      el.classList.toggle("active", on);
      if (on) el.setAttribute("aria-current", "page");
      else el.removeAttribute("aria-current");
    });
    window.scrollTo({top: 0, behavior: "instant"});
    if (name === "catalog") byId("searchTracks").blur();
  }

  async function authorizedFetch(path) {
    const response = await fetch(path, {
      method: "GET",
      headers: {"X-Telegram-Init-Data": telegram.initData},
      cache: "no-store",
    });
    const data = await response.json().catch(() => ({}));
    if (response.status === 401 || response.status === 403) {
      blocked(data.error || "Доступ к SCM MUSIC закрыт.");
      throw new Error("access_denied");
    }
    if (!response.ok || !data.ok) {
      throw new Error(data.error || "Сервис временно недоступен");
    }
    return data;
  }

  async function syncCatalog() {
    if (state.loading) return;
    state.loading = true;
    try {
      const data = await authorizedFetch("/api/music/catalog");
      const activeTrackId = selected()?.id || "";
      state.tracks = Array.isArray(data.tracks) ? data.tracks.filter(
        t => typeof t.id === "string" && typeof t.url === "string" && t.source === "keynata"
      ) : [];
      if (activeTrackId) {
        state.current = state.tracks.findIndex(t => t.id === activeTrackId);
        if (state.current < 0) {
          audio.pause();
          audio.removeAttribute("src");
          audio.load();
        }
      }
      state.catalogLoadedAt = Date.now();
      byId("catalogSubtitle").textContent = state.tracks.length + " композиций, созданных алгоритмами и ИИ.";
      byId("syncStatus").textContent = data.stale ? "Резервная копия каталога" : "Автообновление каждые 6 часов";
      renderRecent();
      renderFilters();
      renderCatalog();
      reflectSong();
    } catch (error) {
      if (error.message !== "access_denied") {
        byId("recentTracks").textContent = "Не удалось обновить каталог ИИ-музыки.";
        byId("catalogTracks").textContent = "Не удалось получить композиции. Открой плеер повторно.";
        toast(error.message);
      }
    } finally {
      state.loading = false;
    }
  }

  audio.addEventListener("play", markPlayback);
  audio.addEventListener("pause", markPlayback);
  audio.addEventListener("loadedmetadata", () => {
    byId("timeDuration").textContent = timeLabel(audio.duration);
  });
  audio.addEventListener("timeupdate", () => {
    const duration = Number.isFinite(audio.duration) && audio.duration > 0
      ? audio.duration : selected()?.duration || 0;
    const percent = duration ? Math.min(100, Math.max(0, audio.currentTime / duration * 100)) : 0;
    byId("progress").value = String(Math.round(percent * 10));
    byId("progress").style.setProperty("--played", percent + "%");
    byId("timeCurrent").textContent = timeLabel(audio.currentTime);
    byId("timeDuration").textContent = timeLabel(duration);
  });
  audio.addEventListener("ended", () => moveSong(1, true));
  audio.addEventListener("error", () => {
    if (selected()) toast("Аудио недоступно у источника. Попробуй другой трек.");
    markPlayback();
  });

  byId("playButton").addEventListener("click", togglePlayback);
  byId("miniPlayButton").addEventListener("click", togglePlayback);
  byId("prevButton").addEventListener("click", () => moveSong(-1));
  byId("nextButton").addEventListener("click", () => moveSong(1));
  byId("miniNextButton").addEventListener("click", () => moveSong(1));
  byId("viewAllButton").addEventListener("click", () => view("catalog"));
  byId("progress").addEventListener("input", ev => {
    if (!selected()) return;
    const duration = Number.isFinite(audio.duration) && audio.duration > 0
      ? audio.duration : 0;
    if (duration) audio.currentTime = duration * Number(ev.target.value) / 1000;
  });
  byId("shuffleButton").addEventListener("click", () => {
    state.shuffle = !state.shuffle;
    byId("shuffleButton").classList.toggle("active", state.shuffle);
    byId("shuffleButton").setAttribute("aria-pressed", String(state.shuffle));
    toast(state.shuffle ? "Случайный порядок включён" : "Случайный порядок выключен");
  });
  byId("repeatButton").addEventListener("click", () => {
    state.repeat = !state.repeat;
    byId("repeatButton").classList.toggle("active", state.repeat);
    byId("repeatButton").setAttribute("aria-pressed", String(state.repeat));
    toast(state.repeat ? "Повтор трека включён" : "Повтор трека выключен");
  });
  document.querySelectorAll(".tab").forEach(button => {
    button.addEventListener("click", () => view(button.dataset.tab));
  });
  byId("searchTracks").addEventListener("input", event => {
    state.query = event.target.value.trim();
    byId("searchClear").hidden = !state.query;
    renderCatalog();
  });
  byId("searchClear").addEventListener("click", () => {
    byId("searchTracks").value = "";
    state.query = "";
    byId("searchClear").hidden = true;
    renderCatalog();
    byId("searchTracks").focus();
  });
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && state.catalogLoadedAt && Date.now() - state.catalogLoadedAt > 6 * 3600 * 1000) {
      syncCatalog();
    }
  });

  async function initialize() {
    if (!telegram?.initData) {
      blocked("Открывай плеер только через кнопку SCM Bot в Telegram.");
      return;
    }
    try {
      telegram.ready();
      telegram.expand();
      telegram.setHeaderColor?.("#080b1b");
      telegram.setBackgroundColor?.("#080b1b");
      const access = await authorizedFetch("/api/music/state");
      const name = String(access.user?.first_name || "SCM").trim();
      byId("profileName").textContent = name.slice(0, 15) || "SCM";
      byId("errorScreen").hidden = true;
      root.hidden = false;
      byId("bottomDock").hidden = false;
      byId("adminPreview").hidden = !access.preview;
      renderFilters();
      await syncCatalog();
    } catch(error) {
      if (error.message !== "access_denied") {
        blocked("Не удалось подключиться к SCM MUSIC. Повтори попытку через бота.");
      }
    }
  }

  initialize();
})();
