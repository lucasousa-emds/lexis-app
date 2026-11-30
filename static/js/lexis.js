    let currentWords = [];
    let currentIndex = 0;
    let currentBatchOffset = 0;
    let batchLimit = (() => {
      try {
        const saved = parseInt(localStorage.getItem("lexis_batch_limit"), 10);
        if ([25, 50, 100, 200].includes(saved)) return saved;
      } catch (_) {}
      return 25;
    })();
    function onBatchLimitChange(val) {
      const next = parseInt(val, 10);
      if (![25, 50, 100, 200].includes(next)) return;
      batchLimit = next;
      try { localStorage.setItem("lexis_batch_limit", String(next)); } catch (_) {}
      currentBatchOffset = 0;
      loadWords(0);
    }
    let batchLocalStates = {};
    let currentAudioObj = null;
    let searchDebounceTimeout = null;
    let currentDeckStats = null;
    let focusReviewHistory = [];

    // Inicialização Inteligente: Carrega automaticamente o deck ativo em estudo (não concluído)
    document.addEventListener("DOMContentLoaded", async () => {
      setupKeyboardShortcuts();
      const batchSel = document.getElementById("select-batch-limit");
      if (batchSel) batchSel.value = String(batchLimit);
      switchModule('study');
      await initCountMode();

      const statusData = await fetchStatus();

      // Determinar o deck atual sendo estudado
      const select = document.getElementById("select-subdeck");
      const activeServerDeck = (statusData && statusData.active_subdeck) || "02k";
      const completedDecks = new Set((statusData && statusData.completed_subdecks) || []);
      const savedDeck = localStorage.getItem("lexi_selected_subdeck");

      let targetDeck = activeServerDeck;
      // Se houver preferência salva e ela NÃO for um deck já 100% concluído:
      if (savedDeck && !completedDecks.has(savedDeck)) {
        const exists = Array.from(select.options).some(o => o.value === savedDeck);
        if (exists) {
          targetDeck = savedDeck;
        }
      }

      select.value = targetDeck;
      updateDeckPickerButton();
      localStorage.setItem("lexi_selected_subdeck", targetDeck);

      await loadWords(0);
    });

    // Notificações Toast
    function showToast(msg, isSuccess = true) {
      const container = document.getElementById("toast-container");
      const toast = document.createElement("div");
      toast.className = "toast";
      toast.style.borderColor = isSuccess ? "var(--accent-cyan)" : "var(--color-unknown)";
      toast.innerHTML = `<span>${isSuccess ? '✓' : '⚠️'}</span> <span>${msg}</span>`;
      container.appendChild(toast);
      setTimeout(() => {
        toast.style.opacity = '0';
        setTimeout(() => toast.remove(), 300);
      }, 3500);
    }

    // Carregar Estatísticas Gerais do Mapa
    async function fetchStatus() {
      try {
        const res = await fetch("/api/status");
        const data = await res.json();
        if (data.stats) {
          document.getElementById("stat-known").innerText = data.stats.acepcoes_conhecidas || 0;
          document.getElementById("stat-unknown").innerText = data.stats.acepcoes_desconhecidas || 0;
          document.getElementById("stat-doubt").innerText = data.stats.acepcoes_duvida || 0;
        }
        const readyCount = (data.ready_gaps !== undefined) ? data.ready_gaps : (data.unlinked_gaps || 0);
        const gapEl = document.getElementById("header-gap-count");
        if (gapEl) {
          gapEl.innerText = readyCount;
          gapEl.style.display = readyCount > 0 ? "inline-block" : "none";
        }
        return data;
      } catch (err) {
        console.error("Erro ao buscar status:", err);
        return null;
      }
    }

    // Carregar Palavras da API (Filtros silenciosos automáticos sem poluição)
    async function loadWords(offset = 0) {
      const subdeck = document.getElementById("select-subdeck").value;
      const status = document.getElementById("select-status").value;
      const pos = document.getElementById("select-pos").value;
      const search = document.getElementById("input-search").value.trim();

      // Skip stopwords e group_by_word sempre ativos silenciosamente por padrão
      const url = `/api/words?subdeck=${subdeck}&status=${status}&pos=${pos}&skip_functional=true&group_by_word=true&search=${encodeURIComponent(search)}&limit=${batchLimit}&offset=${offset}`;
      try {
        const res = await fetch(url);
        const data = await res.json();
        currentWords = data.words || [];
        currentIndex = 0;
        currentBatchOffset = offset;
        if (offset === 0) {
          focusReviewHistory = [];
        }
        updateUndoButtonState();

        // Atualizar Dashboard de Métricas
        if (data.deck_stats) {
          currentDeckStats = data.deck_stats;
          updateDashboardStats(currentDeckStats);
        }

        // Atualizar views
        renderCurrentFocusCard();
        renderBatchTable(data.total || 0);
      } catch (err) {
        console.error("Erro ao carregar palavras:", err);
      }
    }

    function updateDashboardStats(ds) {
      // CEFR Badge do Deck
      if (ds.cefr) {
        const cefrEl = document.getElementById("deck-cefr-text");
        if (cefrEl) {
          const rawSub = String(ds.subdeck || "");
          if (rawSub.startsWith("media:")) {
            const mObj = (typeof mediaDecksCache !== "undefined") ? mediaDecksCache.find(d => d.subdeck === rawSub) : null;
            const cleanLbl = mObj && typeof cleanMediaDisplayTitle === "function" ? cleanMediaDisplayTitle(mObj.title) : "Obra";
            cefrEl.innerText = `OBRA · ${cleanLbl.slice(0, 34)}`;
          } else {
            cefrEl.innerText = `${rawSub.toUpperCase()} · ${ds.cefr.code}`;
          }
        }
      }
      
      // Nível Global Estimado do Usuário
      if (ds.user_level) {
        const userEl = document.getElementById("user-global-level-text");
        if (userEl) userEl.innerText = `Nível ${ds.user_level.code}`;
      }

      // Contador e Porcentagem
      const evalCount = ds.evaluated || 0;
      const totalCount = ds.total || 0;
      const pct = ds.percent || 0;

      const metricsEl = document.getElementById("deck-metrics-text");
      const unitSuffix = ds.unit_label ? ` ${ds.unit_label}` : "";
      if (metricsEl) metricsEl.innerText = `${pct}% (${evalCount}/${totalCount}${unitSuffix})`;
      const fillEl = document.getElementById("focus-progress-fill");
      if (fillEl) fillEl.style.width = `${pct}%`;
    }

    function onSubdeckChange() {
      const subdeck = document.getElementById("select-subdeck").value;
      localStorage.setItem("lexi_selected_subdeck", subdeck);
      if (typeof updateDeckPickerButton === "function") updateDeckPickerButton();
      currentBatchOffset = 0;
      loadWords(0);
    }

    function reloadWords() {
      currentBatchOffset = 0;
      loadWords(0);
    }

    function debounceSearch() {
      clearTimeout(searchDebounceTimeout);
      searchDebounceTimeout = setTimeout(() => {
        reloadWords();
      }, 300);
    }

    // Função de Highlight Dinâmico da Palavra Alvo na Frase
    function highlightWordInSentence(sentence, word, extraSearch = "") {
      if (!sentence) return "";
      let html = "";
      
      // Se o MWLD já destacou a palavra na frase com <i> ou <b>, converte para o highlight luminoso
      if (/<[bi]>[^<]+<\/[bi]>/i.test(sentence)) {
        html = sentence.replace(/<([bi])>([^<]+)<\/\1>/gi, '<span class="highlight-target">$2</span>');
      } else {
        const clean = sentence.replace(/<[^>]+>/g, '');
        if (!word) {
          html = clean;
        } else if (word.includes(" ")) {
          // Highlight inteligente de Chunks / Expressões / Phrasal Verbs
          const parts = word.trim().split(/\s+/);
          const head = parts[0];
          const tail = parts.slice(1).map(p => p.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join("\\s+");

          const irregularMap = {
            'say': ['said'], 'go': ['went', 'gone', 'going', 'goes'], 'see': ['saw', 'seen', 'seeing', 'sees'],
            'make': ['made', 'making', 'makes'], 'take': ['took', 'taken', 'taking', 'takes'],
            'come': ['came', 'coming', 'comes'], 'know': ['knew', 'known', 'knowing', 'knows'],
            'get': ['got', 'gotten', 'getting', 'gets'], 'give': ['gave', 'given', 'giving', 'gives'],
            'find': ['found', 'finding', 'finds'], 'think': ['thought', 'thinking', 'thinks'],
            'tell': ['told', 'telling', 'tells'], 'become': ['became', 'becoming', 'becomes'],
            'leave': ['left', 'leaving', 'leaves'], 'feel': ['felt', 'feeling', 'feels'],
            'bring': ['brought', 'bringing', 'brings'], 'buy': ['bought', 'buying', 'buys'],
            'teach': ['taught', 'teaching', 'teaches'], 'write': ['wrote', 'written', 'writing', 'writes'],
            'run': ['ran', 'running', 'runs'], 'stand': ['stood', 'standing', 'stands'],
            'lose': ['lost', 'losing', 'loses'], 'pay': ['paid', 'paying', 'pays'],
            'meet': ['met', 'meeting', 'meets'], 'sit': ['sat', 'sitting', 'sits'],
            'speak': ['spoke', 'spoken', 'speaking', 'speaks'], 'read': ['read', 'reading', 'reads'],
            'break': ['broke', 'broken', 'breaking', 'breaks'], 'blow': ['blew', 'blown', 'blowing', 'blows'],
            'call': ['called', 'calling', 'calls'], 'turn': ['turned', 'turning', 'turns'],
            'look': ['looked', 'looking', 'looks'], 'put': ['putting', 'puts'],
            'keep': ['kept', 'keeping', 'keeps'], 'set': ['setting', 'sets'],
            'hold': ['held', 'holding', 'holds'], 'fall': ['fell', 'fallen', 'falling', 'falls'],
            'cut': ['cutting', 'cuts'], 'let': ['letting', 'lets'],
            'pick': ['picked', 'picking', 'picks'], 'work': ['worked', 'working', 'works'],
            'catch': ['caught', 'catching', 'catches'], 'carry': ['carried', 'carrying', 'carries'],
            'clean': ['cleaned', 'cleaning', 'cleans'], 'clear': ['cleared', 'clearing', 'clears'],
            'hang': ['hung', 'hanged', 'hanging', 'hangs'], 'hand': ['handed', 'handing', 'hands'],
            'kick': ['kicked', 'kicking', 'kicks'], 'lay': ['laid', 'laying', 'lays'],
            'wear': ['wore', 'worn', 'wearing', 'wears'], 'shut': ['shutting', 'shuts'],
            'pull': ['pulled', 'pulling', 'pulls'], 'pass': ['passed', 'passing', 'passes'],
            'point': ['pointed', 'pointing', 'points'], 'drop': ['dropped', 'dropping', 'drops'],
            'eat': ['ate', 'eaten', 'eating', 'eats'], 'end': ['ended', 'ending', 'ends'],
            'figure': ['figured', 'figuring', 'figures'], 'fill': ['filled', 'filling', 'fills'],
            'cheer': ['cheered', 'cheering', 'cheers'], 'dress': ['dressed', 'dressing', 'dresses'],
            'grow': ['grew', 'grown', 'growing', 'grows'], 'calm': ['calmed', 'calming', 'calms'],
            'show': ['showed', 'shown', 'showing', 'shows']
          };

          const headForms = [head, `${head}s`, `${head}ed`, `${head}ing`];
          const irr = irregularMap[head.toLowerCase()];
          if (irr) headForms.push(...irr);
          const headPattern = `(?:${headForms.join('|')})`;

          // Suporta chunks contíguos ou com pronomes/objetos intercalados (ex: "turn it off", "pick him up")
          const chunkPattern = new RegExp(`\\b(${headPattern}(?:\\s+[a-zA-Z0-9'\\-]{1,15}){0,2}\\s+${tail})\\b`, 'gi');
          if (chunkPattern.test(clean)) {
            html = clean.replace(chunkPattern, '<span class="highlight-target">$1</span>');
          } else {
            const litPattern = new RegExp(`\\b(${word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&').replace(/\\s+/g, '\\s+')})\\b`, 'gi');
            if (litPattern.test(clean)) {
              html = clean.replace(litPattern, '<span class="highlight-target">$1</span>');
            } else {
              html = clean;
            }
          }
        } else {
          // Casar a palavra, plural e flexões regulares
          const pattern = new RegExp(`\\b(${word}[a-zA-Z]*)\\b`, 'gi');
          if (pattern.test(clean)) {
            html = clean.replace(pattern, '<span class="highlight-target">$1</span>');
          } else {
            const irregularMap = {
              'say': ['said'], 'go': ['went', 'gone'], 'see': ['saw', 'seen'], 'make': ['made'],
              'take': ['took', 'taken'], 'come': ['came'], 'know': ['knew', 'known'],
              'get': ['got', 'gotten'], 'give': ['gave', 'given'], 'find': ['found'],
              'think': ['thought'], 'tell': ['told'], 'become': ['became'], 'leave': ['left'],
              'feel': ['felt'], 'bring': ['brought'], 'buy': ['bought'], 'teach': ['taught'],
              'write': ['wrote', 'written'], 'run': ['ran'], 'stand': ['stood'], 'lose': ['lost'],
              'pay': ['paid'], 'meet': ['met'], 'sit': ['sat'], 'speak': ['spoke', 'spoken'], 'read': ['read']
            };
            const irr = irregularMap[word.toLowerCase()];
            let replaced = false;
            if (irr) {
              for (const v of irr) {
                const pIrr = new RegExp(`\\b(${v})\\b`, 'gi');
                if (pIrr.test(clean)) {
                  html = clean.replace(pIrr, '<span class="highlight-target">$1</span>');
                  replaced = true;
                  break;
                }
              }
            }
            if (!replaced) html = clean;
          }
        }
      }

      // Se houver termo pesquisado diferente da palavra-alvo (ex: busca em todas as frases), destaca também
      if (extraSearch && extraSearch.trim().length >= 2) {
        const s = extraSearch.trim();
        if (s.toLowerCase() !== (word || "").toLowerCase()) {
          const sPat = new RegExp(`\\b(${s}[a-zA-Z]*)\\b`, 'gi');
          html = html.replace(sPat, '<span class="highlight-target highlight-search" title="Termo pesquisado">$1</span>');
        }
      }

      return html;
    }

    // Formatar e Destacar a Palavra Traduzida em Português
    function _normWordPt(str) {
      return String(str || '')
        .toLowerCase()
        .normalize('NFD')
        .replace(/[\u0300-\u036f]/g, '')
        .replace(/ph/g, 'f')
        .replace(/[^a-z]/g, '');
    }

    function _isLikelyCognate(enWord, ptWord) {
      const a = _normWordPt(enWord);
      const b = _normWordPt(ptWord);
      if (a.length < 4 || b.length < 4) return false;
      let pref = 0;
      const minLen = Math.min(a.length, b.length);
      while (pref < minLen && a[pref] === b[pref]) pref++;
      if (pref >= 5) return true;
      if (pref >= 4 && pref / minLen >= 0.6) return true;
      // Também aceita variação vocálica ou inversão er/re (ex.: disaster / desastres, filter / filtro)
      if (a[0] === b[0] && minLen >= 5) {
        let same = 0;
        for (let i = 0; i < minLen; i++) if (a[i] === b[i]) same++;
        if (same / minLen >= 0.72) return true;
        const ca = a.replace(/[aeiou]/g, '');
        const cb = b.replace(/[aeiou]/g, '');
        if (ca.length >= 4 && cb.length >= 4 && ca.slice(0, 4) === cb.slice(0, 4)) {
          return true;
        }
      }
      return false;
    }

    function formatPortugueseSentence(ptSentence, enWord, defPt, enSentence = "") {
      if (!ptSentence) return "";
      const wLower = (enWord || "").toLowerCase().trim();

      // 1. Se já contém <b> ou <i> da tradução com tag preservada
      if (/<[bi]>[^<]+<\/[bi]>/i.test(ptSentence)) {
        let cleaned = ptSentence;

        // Separar pronomes oblíquos da tag (ex: <b>me ajudaria</b> -> me <b>ajudaria</b>)
        if (!['me', 'him', 'her', 'us', 'them', 'it', 'you'].includes(wLower)) {
          cleaned = cleaned.replace(/<([bi])>(me|te|se|nos|vos|lhe|lhes|o|a|os|as)\s+([^<]+)<\/\1>/gi, '$2 <$1>$3</$1>');
        }

        // Separar artigos/preposições da tag (ex: <b>um carro</b> -> um <b>carro</b>)
        if (!['a', 'an', 'the', 'of', 'in', 'on', 'at', 'to', 'for', 'by'].includes(wLower)) {
          cleaned = cleaned.replace(/<([bi])>(o|a|os|as|um|uma|uns|umas|de|do|da|dos|das|em|no|na|nos|nas|ao|à|aos|às|por|pelo|pela|pelos|pelas)\s+([^<]+)<\/\1>/gi, '$2 <$1>$3</$1>');
        }

        // Corrigir inversão de substantivo composto EN->PT (ex: "meat <b>sauce</b>" -> "molho de <b>carne</b>")
        if (enSentence && wLower) {
          const preModMatch = String(enSentence).match(/([a-zA-Z]+)\s+<[bi]>([^<]+)<\/[bi]>/i);
          const nonModWords = new Set(['a', 'an', 'the', 'of', 'in', 'on', 'at', 'to', 'for', 'by', 'with', 'from', 'as', 'is', 'are', 'was', 'were', 'be', 'been', 'have', 'has', 'had', 'do', 'does', 'did', 'not', 'no', 'my', 'your', 'his', 'her', 'its', 'our', 'their', 'this', 'that', 'these', 'those', 'and', 'or', 'but']);
          const enHasPreModifier = Boolean(preModMatch && !nonModWords.has(preModMatch[1].toLowerCase()));
          if (enHasPreModifier) {
            cleaned = cleaned.replace(
              /([a-záàâãéèêíïóôõöúçñ]{3,})\s+(de|do|da|dos|das)\s+<([bi])>([^<]+)<\/\3>/gi,
              (full, headPt, prepPt, tag, taggedPt) => {
                if (_isLikelyCognate(wLower, taggedPt)) return full;
                const ptStop = new Set(['uma', 'uns', 'umas', 'para', 'com', 'sem', 'por', 'que', 'mais', 'muito', 'outro', 'outra', 'outros', 'outras']);
                if (ptStop.has(headPt.toLowerCase())) return full;
                return `<${tag}>${headPt}</${tag}> ${prepPt} ${taggedPt}`;
              }
            );
          }
        }

        return cleaned.replace(/<[bi]>([^<]+)<\/[bi]>/gi, '<span class="highlight-target">$1</span>');
      }

      const clean = ptSentence.replace(/<[^>]+>/g, '');
      if (!enWord) return clean;

      // 2. Heurística gramatical precisa para verbos modais e auxiliares
      if (wLower === 'would') {
        const condMatch = clean.match(/\b([a-záàâãéèêíïóôõöúçñ]+(?:ria|riam|ríamos))\b/i);
        if (condMatch) {
          return clean.replace(new RegExp(`\\b(${condMatch[1]})\\b`, 'i'), '<span class="highlight-target">$1</span>');
        }
      } else if (wLower === 'will' || wLower === "'ll") {
        const futMatch = clean.match(/\b([a-záàâãéèêíïóôõöúçñ]+(?:rá|rão|rei|remos)|irá|irão|vai|vão)\b/i);
        if (futMatch) {
          return clean.replace(new RegExp(`\\b(${futMatch[1]})\\b`, 'i'), '<span class="highlight-target">$1</span>');
        }
      }

      // 3. Mapeamento de termos frequentes de alta precisão
      const commonTranslations = {
        'this': ['esta', 'este', 'isto', 'essa', 'esse', 'isso'],
        'that': ['aquela', 'aquele', 'aquilo', 'essa', 'esse', 'isso'],
        'these': ['estas', 'estes', 'essas', 'esses'],
        'those': ['aquelas', 'aqueles', 'essas', 'esses'],
        'say': ['disse', 'dizer', 'diz', 'disseram', 'falou'],
        'said': ['disse', 'disseram', 'falou'],
        'not': ['não', 'nao'],
        'what': ['qual', 'que', 'o que'],
        'who': ['quem'],
        'where': ['onde', 'aonde'],
        'when': ['quando'],
        'why': ['por que', 'porque', 'por quê'],
        'how': ['como', 'quanto'],
        'all': ['todos', 'todas', 'todo', 'toda', 'tudo'],
        'one': ['um', 'uma', 'único'],
        'can': ['pode', 'podem', 'posso', 'consigo', 'consegue'],
        'could': ['poderia', 'poderiam', 'podia', 'pude', 'pôde'],
        'should': ['deveria', 'deveriam', 'deve'],
        'must': ['deve', 'devem', 'precisa'],
        'have': ['tem', 'ter', 'tinha', 'têm', 'possuo'],
        'has': ['tem', 'possui'],
        'had': ['tinha', 'tinham', 'havia'],
        'do': ['fazer', 'faz', 'fez', 'faço'],
        'did': ['fez', 'fizeram', 'fiz'],
        'see': ['ver', 'vê', 'vejo', 'viu'],
        'saw': ['viu', 'viram'],
        'push': ['empurrar', 'empurra', 'empurrou', 'pressionar'],
        'pull': ['puxar', 'puxa', 'puxou'],
        'drive': ['dirigir', 'dirige', 'cravou', 'pregar']
      };

      const candidates = commonTranslations[wLower] || [];
      for (const cand of candidates) {
        const p = new RegExp(`\\b(${cand})\\b`, 'i');
        if (p.test(clean)) {
          return clean.replace(p, '<span class="highlight-target">$1</span>');
        }
      }

      // 4. Fallback por cognato direto (ex.: disaster -> desastres, organize -> organizando)
      if (wLower.length >= 4 && !wLower.includes(' ')) {
        const ptTokens = clean.match(/[a-záàâãéèêíïóôõöúçñ]{4,}/gi) || [];
        const matchTok = ptTokens.find(tok => _isLikelyCognate(wLower, tok));
        if (matchTok) {
          const escTok = matchTok.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
          return clean.replace(new RegExp(`(${escTok})`, 'i'), '<span class="highlight-target">$1</span>');
        }
      }

      return clean;
    }

    let currentExampleIndex = 0;
    let currentSentenceAudioUrl = "";

    function getWordSentences(item) {
      if (item && item.sentences && item.sentences.length > 0) {
        return item.sentences;
      }
      const s = [];
      if (item && item.example_1) {
        let srcLabel = "Dicionário MWLD";
        if (item.chunk_type === "phrasal_verb" || item.pos === "phrasal verb") srcLabel = "Phrasal Verbs in Context";
        else if (item.chunk_type === "collocation" || item.pos === "collocation") srcLabel = "Oxford Collocations";
        else if (item.chunk_type === "idiom" || item.pos === "idiom") srcLabel = "Native Idioms & Chunks";

        s.push({
          en: item.example_1,
          pt: item.example_1_pt || "",
          source: srcLabel,
          theme: item.theme_1 || item.theme || "Conversação & Geral",
          audio: item.audio_url || "",
          nid: null
        });
      }
      if (item && item.example_2) {
        s.push({
          en: item.example_2,
          pt: item.example_2_pt || "",
          source: "Dicionário MWLD",
          theme: item.theme_2 || item.theme || "Conversação & Geral",
          audio: item.audio_url || "",
          nid: null
        });
      }
      if (s.length === 0 && item) {
        s.push({
          en: `The ${item.word} is important.`,
          pt: "Frase de contexto.",
          source: "Geral",
          theme: "Conversação & Geral",
          audio: item.audio_url || "",
          nid: null
        });
      }
      return s;
    }

    function displayExample(sentences, idx, item, searchVal) {
      if (!sentences || sentences.length === 0) return;
      const safeIdx = Math.max(0, Math.min(idx, sentences.length - 1));
      const chosen = sentences[safeIdx];

      // Atualizar tema e indicador de origem da frase de forma elegante e independente
      const themeEl = document.getElementById("focus-theme");
      if (themeEl) {
        const cleanTheme = stripUiEmojis(chosen.theme || item.theme || "Conversação");
        themeEl.innerText = cleanTheme;
        themeEl.title = cleanTheme;
      }
      const sourceEl = document.getElementById("focus-source");
      if (sourceEl) {
        sourceEl.style.display = "inline-flex";
        if (chosen.source === "Mairo Vergara") {
          sourceEl.innerText = "Mairo Vergara";
          sourceEl.className = "source-badge source-mairo";
          sourceEl.title = "Frase do Acervo Mairo Vergara";
        } else {
          sourceEl.innerText = "MWLD";
          sourceEl.className = "source-badge source-mwld";
          sourceEl.title = "Dicionário Merriam-Webster";
        }
      }

      // Exemplo em inglês com destaque
      const exEl = document.getElementById("focus-example");
      if (exEl) {
        exEl.innerHTML = highlightWordInSentence(chosen.en, item.word, searchVal);
      }

      // Tradução em português
      const ptEl = document.getElementById("focus-example-pt");
      const mobTxEl = document.getElementById("focus-mobile-translation");
      const updateMobileMeaning = (ptSentenceHtml, defPtRaw) => {
        if (!mobTxEl) return;
        const m = String(ptSentenceHtml || "").match(/<span class="highlight-target">([^<]+)<\/span>/i);
        if (m && m[1]) {
          mobTxEl.textContent = m[1].trim();
        } else {
          const cleanDef = String(defPtRaw || "").replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim();
          mobTxEl.textContent = cleanDef ? (cleanDef.length > 78 ? cleanDef.slice(0, 75) + "..." : cleanDef) : "";
        }
      };
      if (ptEl) {
        const cleanEn = chosen.en.replace(/<[^>]+>/g, '').trim().toLowerCase();
        if (chosen.pt && chosen.pt.trim().toLowerCase() !== cleanEn) {
          const formattedPt = formatPortugueseSentence(chosen.pt, item.word, item.definition_pt, chosen.en);
          ptEl.innerHTML = formattedPt;
          updateMobileMeaning(formattedPt, item.definition_pt);
        } else {
          ptEl.innerText = "Traduzindo frase contextual...";
          updateMobileMeaning("", item.definition_pt);
          fetchSentenceTranslation(item, safeIdx);
        }
      }

      // Botão de ciclar com contagem real e botão de curadoria Jev
      const btnCycle = document.getElementById("btn-cycle-example");
      const btnCurate = document.getElementById("btn-curate-example");
      if (sentences.length > 1) {
        if (btnCycle) {
          btnCycle.style.display = "inline-flex";
          btnCycle.innerHTML = `<span>Outro Exemplo [E] (${safeIdx + 1}/${sentences.length})</span>`;
        }
        if (btnCurate) {
          btnCurate.style.display = "inline-flex";
          btnCurate.innerHTML = `<span>Curar com Jev</span>`;
        }
      } else {
        if (btnCycle) btnCycle.style.display = "none";
        if (btnCurate) btnCurate.style.display = "none";
      }

      // Áudio da frase
      currentSentenceAudioUrl = chosen.audio || item.audio_url || "";
    }

    async function curateSentenceWithJev() {
      const item = getFocusItem();
      if (!item) return;
      const sentences = getWordSentences(item);
      if (!sentences || sentences.length <= 1) return;

      const btn = document.getElementById("btn-curate-example");
      if (btn) {
        btn.disabled = true;
        btn.innerHTML = `<span>⏳</span> <span>Curando...</span>`;
      }

      try {
        const res = await fetch("/api/curate-sentence", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            word: item.word,
            definition: item.definition_en || "",
            sentences: sentences
          })
        });
        const data = await res.json();
        if (data.success && data.best_sentence) {
          const foundIdx = sentences.findIndex(s => s.en.trim() === data.best_sentence.en.trim());
          if (foundIdx !== -1) {
            currentExampleIndex = foundIdx;
            displayExample(sentences, currentExampleIndex, item);
            showToast(`✨ Jev escolheu a melhor frase i+1 (${foundIdx + 1}/${sentences.length}) com contexto autêntico!`, true);
          }
        } else {
          showToast("Aviso: Jev Curador não pôde avaliar no momento.", false);
        }
      } catch (err) {
        console.error("Erro na curadoria Jev:", err);
        showToast("Erro ao conectar à API Jev", false);
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.innerHTML = `<span>✨</span> <span>Curada [Jev]</span>`;
        }
      }
    }

    // Formatação elegante de definições (remove tags brutas e destaca padrões de uso)
    function formatDefinitionHtml(rawText) {
      if (!rawText) return "";
      let clean = String(rawText).trim();
      clean = clean.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&');
      // Trata padrões de uso como [often + <i>of</i>] ou [frequentemente + <i>do</i>]
      clean = clean.replace(/\[([^\]]+)\]/g, (match, p1) => {
        const inner = p1.replace(/<([bi])>([^<]+)<\/\1>/gi, '<$1 class="def-em">$2</$1>');
        return `<span class="def-usage-tag">[${inner}]</span> `;
      });
      // Converte tags <i> e <b> residuais para classe estilizada
      clean = clean.replace(/<([bi])>([^<]+)<\/\1>/gi, '<$1 class="def-em">$2</$1>');
      clean = clean.replace(/<br\s*\/?>\s*/gi, '<br>');
      clean = clean.replace(/(<br>){2,}/gi, '<br>');
      clean = clean.replace(/^<br>|<br>$/gi, '');
      return clean.trim();
    }

    // ==========================================
    // RENDERIZAÇÃO DO MODO FOCO (1-POR-1)
    // ==========================================
    function renderCurrentFocusCard() {
      const card = document.getElementById("focus-card");
      if (card) {
        card.style.transition = "none";
        card.style.transform = "none";
        card.style.opacity = "1";
        card.style.borderColor = "";
        card.style.boxShadow = "";
      }
      const searchVal = document.getElementById("input-search").value.trim();

      if (!currentWords || currentWords.length === 0 || currentIndex >= currentWords.length) {
        if (searchVal) {
          document.getElementById("focus-word").innerText = searchVal;
          document.getElementById("focus-subdeck").innerText = "NOVO";
          document.getElementById("focus-pos").innerText = "CUSTOM";
          document.getElementById("focus-ipa").innerText = "";
          document.getElementById("focus-def-en").innerText = `Nenhum exemplo nativo encontrado para "${searchVal}" no acervo de 66.000 notas.`;
          document.getElementById("focus-def-pt").innerHTML = `<button class="btn-primary" style="margin-top:10px; padding: 8px 16px; font-size:13px;" onclick="addCustomWord('${searchVal.replace(/'/g, "\\'")}')">➕ Adicionar "${searchVal}" como Gap I+1 no Anki</button>`;
          document.getElementById("focus-example").innerText = `Exemplo: I heard "${searchVal}" today.`;
          document.getElementById("focus-example-pt").innerText = "Clique no botão acima para cadastrar sua própria frase e significado.";
          document.getElementById("focus-theme").innerText = "✍️ Vocabulário do Dia a Dia";
          document.getElementById("focus-false-cognate").style.display = "none";
          const fcBadge = document.getElementById("focus-badge-false-friend");
          if (fcBadge) fcBadge.style.display = "none";
          return;
        }

        const curDeck = document.getElementById("select-subdeck").value;
        const isFinished = currentDeckStats && currentDeckStats.remaining === 0;
        document.getElementById("focus-word").innerText = isFinished ? "🎉 Deck Concluído!" : "Lote Concluído!";
        document.getElementById("focus-ipa").innerText = isFinished ? "100%" : "✓";
        document.getElementById("focus-def-en").innerText = isFinished
          ? `Todas as palavras do Deck ${curDeck.toUpperCase()} foram avaliadas com sucesso!`
          : "Todas as palavras deste lote foram avaliadas.";

        let nextBtnHtml = "";
        if (curDeck !== "all" && curDeck !== "10k") {
          nextBtnHtml = `<button class="btn-primary" style="margin-top:12px; padding: 10px 20px; font-size:13px; font-weight:700; cursor:pointer;" onclick="advanceToNextSubdeck()">Avançar para o Próximo Deck 🚀</button>`;
        }
        document.getElementById("focus-def-pt").innerHTML = (isFinished && nextBtnHtml)
          ? nextBtnHtml
          : "Selecione outro deck ou avance para a próxima página.";
        document.getElementById("focus-example").innerText = isFinished ? "Parabéns pelo progresso!" : "Excelente trabalho de triagem!";
        document.getElementById("focus-example-pt").innerText = "Nenhuma pendência neste segmento.";
        document.getElementById("focus-theme").innerText = isFinished ? "🏆 100% Dominado" : "Concluído";
        document.getElementById("focus-false-cognate").style.display = "none";
        const fcBadgeFin = document.getElementById("focus-badge-false-friend");
        if (fcBadgeFin) fcBadgeFin.style.display = "none";
        const jevPanelFinished = document.getElementById("focus-jev-panel");
        if (jevPanelFinished) jevPanelFinished.style.display = "none";
        return;
      }

      const item = currentWords[currentIndex];
      document.getElementById("focus-word").innerText = item.word;

      const subdeckBadge = document.getElementById("focus-subdeck");
      const posBadge = document.getElementById("focus-pos");

      let sLabel = (item.subdeck || "").toUpperCase();
      if (item.subdeck === "pv-top150") sLabel = "🎯 TOP 150 PV";
      else if (item.subdeck === "pv-all") sLabel = "📚 PHRASAL VERBS";
      else if (item.subdeck === "collocations") sLabel = "🔗 COLLOCATIONS";
      else if (item.subdeck === "idioms") sLabel = "💡 IDIOMS";
      subdeckBadge.innerText = sLabel;

      let posLabel = (item.pos || "WORD").toUpperCase();
      posBadge.innerText = posLabel;

      if (item.chunk_type === "phrasal_verb" || item.pos === "phrasal verb") {
        posBadge.style.background = "rgba(16, 185, 129, 0.22)";
        posBadge.style.color = "#34d399";
        posBadge.style.borderColor = "rgba(16, 185, 129, 0.4)";
      } else if (item.chunk_type === "collocation" || item.pos === "collocation") {
        posBadge.style.background = "rgba(99, 102, 241, 0.22)";
        posBadge.style.color = "#a5b4fc";
        posBadge.style.borderColor = "rgba(99, 102, 241, 0.4)";
      } else if (item.chunk_type === "idiom" || item.pos === "idiom") {
        posBadge.style.background = "rgba(217, 70, 239, 0.22)";
        posBadge.style.color = "#f0abfc";
        posBadge.style.borderColor = "rgba(217, 70, 239, 0.4)";
      } else {
        posBadge.style.background = "";
        posBadge.style.color = "";
        posBadge.style.borderColor = "";
      }
      document.getElementById("focus-ipa").innerText = item.ipa ? `/${item.ipa}/` : "";
      const themeEl = document.getElementById("focus-theme");
      if (themeEl) {
        themeEl.innerText = item.theme ? item.theme : "Conversação";
      }
      document.getElementById("focus-def-en").innerHTML = formatDefinitionHtml(item.definition_en);
      document.getElementById("focus-def-pt").innerHTML = formatDefinitionHtml(item.definition_pt || "Carregando tradução...");

      // Falso Cognato Preventivo
      const fcAlert = document.getElementById("focus-false-cognate");
      const fcBadge = document.getElementById("focus-badge-false-friend");
      if (item.false_cognate) {
        document.getElementById("focus-false-cognate-text").innerText = item.false_cognate;
        fcAlert.style.display = "flex";
        if (fcBadge) fcBadge.style.display = "inline-flex";
      } else {
        fcAlert.style.display = "none";
        if (fcBadge) fcBadge.style.display = "none";
      }

      // Reset Painel Jev e definição mobile
      const focusCardEl = document.getElementById("focus-card");
      if (focusCardEl) focusCardEl.classList.remove("show-mobile-def");
      const mobDefBtn = document.getElementById("btn-mobile-def-toggle");
      if (mobDefBtn) mobDefBtn.textContent = "Ver definição";
      const jevPanel = document.getElementById("focus-jev-panel");
      if (jevPanel) jevPanel.style.display = "none";
      const btnJev = document.getElementById("btn-jev-analyze");
      if (btnJev) btnJev.innerHTML = `<span>Jev IA [J]</span>`;

      currentExampleIndex = 0;
      const sentences = getWordSentences(item);
      displayExample(sentences, currentExampleIndex, item, searchVal);

      // Se a definição PT não estiver em cache, traduzir
      if (!item.definition_pt) {
        fetchDefTranslation(item);
      }

      // Atualizar contagem dinâmica nos botões de marcar restantes do lote
      const batchRem = (currentWords && currentWords.length > currentIndex) ? (currentWords.length - currentIndex) : 0;
      const btnFocusBatch = document.getElementById("btn-focus-mark-batch");
      if (btnFocusBatch) {
        btnFocusBatch.innerHTML = `⚡ Marcar Restantes do Lote (${batchRem}) como Conhecidas <span style="opacity:0.7; font-size:11px;">[K]</span>`;
      }
      const btnHeaderBatch = document.getElementById("btn-mark-batch-remaining");
      if (btnHeaderBatch) {
        btnHeaderBatch.innerText = `⚡ Marcar Restantes do Lote (${batchRem}) como Conhecidas`;
      }

      // IMPORTANTE: SEM AUTO-PLAY! O áudio só toca se o usuário clicar ou apertar tecla A
    }

    async function fetchDefTranslation(item) {
      try {
        const res = await fetch("/api/translate", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ text: item.definition_en })
        });
        const data = await res.json();
        if (data.translation) {
          item.definition_pt = data.translation;
          if (currentWords[currentIndex] && currentWords[currentIndex].id === item.id) {
            document.getElementById("focus-def-pt").innerHTML = formatDefinitionHtml(data.translation);
          }
        }
      } catch (e) {
        console.error("Erro ao traduzir definição:", e);
      }
    }

    async function fetchSentenceTranslation(item, exIdx = 0) {
      if (!item) return;
      const sentence = (item.sentences && item.sentences[exIdx]) ? item.sentences[exIdx].en : (exIdx === 0 ? item.example_1 : item.example_2);
      if (!sentence) return;

      try {
        const res = await fetch("/api/translate", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ text: sentence, word: item.word })
        });
        const data = await res.json();
        const cleanRaw = sentence.replace(/<[^>]+>/g, '').trim();
        if (data.translation && data.translation.trim().toLowerCase() !== cleanRaw.toLowerCase()) {
          if (item.sentences && item.sentences[exIdx]) {
            item.sentences[exIdx].pt = data.translation;
          }
          if (exIdx === 0) {
            item.example_1_pt = data.translation;
          } else {
            item.example_2_pt = data.translation;
          }
          if (currentWords[currentIndex] && currentWords[currentIndex].id === item.id && currentExampleIndex === exIdx) {
            const curSents = getWordSentences(item);
            const curEn = (curSents[exIdx] && curSents[exIdx].en) || item.example_1 || "";
            document.getElementById("focus-example-pt").innerHTML = formatPortugueseSentence(data.translation, item.word, item.definition_pt, curEn);
          }
        }
      } catch (e) {
        console.error("Erro ao traduzir frase:", e);
      }
    }

    // Tocar áudio apenas manualmente com feedback visual
    function playCurrentAudio() {
      if (!currentWords || currentIndex >= currentWords.length) return;
      const item = currentWords[currentIndex];
      const targetAudio = currentSentenceAudioUrl || (item && item.audio_url);
      const btn = document.getElementById("focus-audio-btn");
      if (targetAudio) {
        if (currentAudioObj) {
          currentAudioObj.pause();
        }
        currentAudioObj = new Audio(targetAudio);
        if (btn) btn.classList.add("playing");
        currentAudioObj.onended = () => { if (btn) btn.classList.remove("playing"); };
        currentAudioObj.onerror = () => {
          if (btn) btn.classList.remove("playing");
          showToast("Áudio indisponível para esta frase", false);
        };
        currentAudioObj.play().catch(e => {
          if (btn) btn.classList.remove("playing");
          console.log("Áudio bloqueado:", e);
        });
      } else {
        showToast("Áudio indisponível para esta palavra", false);
      }
    }

    // ==========================================
    // DIAGNÓSTICO COGNITIVO COM TYPESAFE JEV IA
    // ==========================================
    async function triggerJevAnalysis() {
      if (!currentWords || currentIndex >= currentWords.length) return;
      const item = currentWords[currentIndex];
      const btn = document.getElementById("btn-jev-analyze");
      const panel = document.getElementById("focus-jev-panel");

      if (panel.style.display !== "none") {
        panel.style.display = "none";
        return;
      }

      // Se já analisado nesta sessão, renderiza instantaneamente da memória (Zero latência)
      if (item.jev_analysis) {
        renderJevAnalysisContent(item.jev_analysis);
        panel.style.display = "flex";
        return;
      }

      btn.disabled = true;
      btn.innerHTML = `<span aria-hidden="true">⏳</span> <span>Analisando Jev...</span>`;

      try {
        const sentences = getWordSentences(item);
        const curSentence = (sentences && sentences[currentExampleIndex]) ? sentences[currentExampleIndex].en : (item.example_1 || "");

        const res = await fetch("/api/jev-analyze", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            word: item.word,
            definition: item.definition_en || "",
            sentence: curSentence
          })
        });
        const data = await res.json();
        btn.innerHTML = `<span>Jev IA [J]</span>`;

        if (!data.success || !data.analysis) {
          showToast("Aviso: Jev IA temporariamente indisponível.", false);
          return;
        }

        item.jev_analysis = data.analysis;
        renderJevAnalysisContent(item.jev_analysis);
        panel.style.display = "flex";
      } catch (err) {
        btn.innerHTML = `<span>Jev IA [J]</span>`;
        console.error("Erro ao invocar Jev:", err);
        showToast("Erro ao conectar à Jev IA", false);
      } finally {
        btn.disabled = false;
      }
    }

    function renderJevAnalysisContent(an) {
      const badges = document.getElementById("focus-jev-badges");
      const body = document.getElementById("focus-jev-body");

      let cogBadge = "";
      if (an.cognate_type === "transparent") {
        cogBadge = `<span class="badge-jev-cognate badge-cognate-transparent">🟢 Cognato Transparente (${Math.round(an.cognate_confidence * 100)}%)</span>`;
      } else if (an.cognate_type === "false_friend") {
        cogBadge = `<span class="badge-jev-cognate badge-cognate-false_friend">⚠️ FALSO COGNATO (${Math.round(an.cognate_confidence * 100)}%)</span>`;
      } else {
        cogBadge = `<span class="badge-jev-cognate badge-cognate-opaque">⚪ Raiz Opaca / Distinta</span>`;
      }

      badges.innerHTML = cogBadge;

      // Ativação preventiva de falso amigo se Jev detectar alto risco
      if (an.cognate_type === "false_friend" || an.confusion_risk >= 0.70) {
        const fcBadge = document.getElementById("focus-badge-false-friend");
        if (fcBadge) fcBadge.style.display = "inline-flex";
        const fcAlert = document.getElementById("focus-false-cognate");
        if (fcAlert && (!item.false_cognate || fcAlert.style.display === "none")) {
          document.getElementById("focus-false-cognate-text").innerText = `Alerta Jev (${Math.round(an.cognate_confidence * 100)}% conf.): Alto risco de confusão ou falso amigo para falantes de português!`;
          fcAlert.style.display = "flex";
        }
      }

      const riskLabel = an.confusion_risk < 0.35 
        ? `<span style="color:#34d399;">Baixo (${an.confusion_risk})</span>` 
        : (an.confusion_risk < 0.70 ? `<span style="color:#fbbf24;">Moderado (${an.confusion_risk})</span>` : `<span style="color:#f87171;">Alto (${an.confusion_risk})</span>`);

      const sentQLabel = an.sentence_quality >= 1.4 
        ? `<span style="color:#34d399;">🌟 Ótima para Flashcard (${an.sentence_quality})</span>` 
        : (an.sentence_quality >= 0.8 ? `<span style="color:#fbbf24;">Boa Contextualização (${an.sentence_quality})</span>` : `<span style="color:#f87171;">Frase Genérica (${an.sentence_quality})</span>`);

      const hookMap = {
        "latin_root": "🔗 Conectar com a raiz cognata em português",
        "contrast_warning": "🚫 Atenção ao contraste: memorize o que NÃO significa",
        "vivid_scene": "🎬 Ancorar em cena visual ou ação física marcante",
        "usage_pattern": "🧩 Focar na regência e combinação de palavras (collocation)"
      };
      const hookText = hookMap[an.pedagogical_hook] || "Fixação em repetição espaçada";

      body.innerHTML = `
        <div class="jev-panel-grid">
          <div class="jev-metric-box">
            <span class="jev-metric-title">Risco de Confusão</span>
            <span class="jev-metric-val">${riskLabel}</span>
          </div>
          <div class="jev-metric-box">
            <span class="jev-metric-title">Qualidade da Frase i+1</span>
            <span class="jev-metric-val">${sentQLabel}</span>
          </div>
          <div class="jev-metric-box" style="grid-column: 1 / -1;">
            <span class="jev-metric-title">Estratégia Mnemônica Sugerida</span>
            <span class="jev-metric-val" style="color: #c084fc; font-weight: 600;">${hookText}</span>
          </div>
        </div>
      `;
    }

    async function autoApproveBatchCognates() {
      if (!currentWords || currentWords.length === 0) {
        showToast("Nenhuma palavra pendente no lote.", false);
        return;
      }
      const pendingWords = currentWords.slice(currentIndex).map(w => w.word);
      if (pendingWords.length === 0) {
        showToast("Todas as palavras do lote já foram avaliadas.", false);
        return;
      }

      const btn = document.getElementById("btn-auto-approve-cognates");
      if (btn) btn.innerHTML = `<span>⏳</span> <span>Analisando com Jev...</span>`;

      try {
        const res = await fetch("/api/auto-approve-cognates", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ words: pendingWords })
        });
        const data = await res.json();
        if (btn) btn.innerHTML = `✨ Auto-Aprovar Cognatos (Jev)`;

        if (data.success) {
          const count = data.approved_count || 0;
          if (count > 0) {
            showToast(`🎉 Jev aprovou automaticamente ${count} cognatos transparentes!`, true);
            await fetchStatus();
            await loadWords(currentBatchOffset);
          } else {
            showToast("Nenhum cognato transparente óbvio encontrado nos termos restantes.", false);
          }
        }
      } catch (e) {
        if (btn) btn.innerHTML = `✨ Auto-Aprovar Cognatos (Jev)`;
        console.error("Erro em autoApproveBatchCognates:", e);
        showToast("Erro ao processar cognatos com Jev", false);
      }
    }

    async function evaluateCurrent(status) {
      if (!currentWords || currentIndex >= currentWords.length) return;

      // Feedback tátil háptico em smartphones/tablets
      if (window.navigator && window.navigator.vibrate) {
        try {
          if (status === "conhecido") window.navigator.vibrate(18);
          else if (status === "desconhecido") window.navigator.vibrate([30, 45, 30]);
          else if (status === "duvida") window.navigator.vibrate(35);
        } catch (e) {}
      }

      const item = currentWords[currentIndex];

      const sentences = getWordSentences(item);
      const safeIdx = Math.max(0, Math.min(currentExampleIndex, sentences.length - 1));
      const chosenSent = sentences[safeIdx] || sentences[0];
      const chosenEx = chosenSent.en;
      const chosenNid = chosenSent.nid || null;
      const subdeckVal = document.getElementById("select-subdeck").value;

      const payload = {
        id: item.id,
        word: item.word,
        pos: item.pos,
        subdeck: subdeckVal,
        definition_en: item.definition_en,
        definition_pt: item.definition_pt,
        example_1: chosenEx,
        card_id: chosenNid,
        status: status
      };

      // Atualização imediata local do progresso do deck (Zero lag)
      if (currentDeckStats) {
        currentDeckStats.evaluated++;
        currentDeckStats.remaining = Math.max(0, currentDeckStats.remaining - 1);
        currentDeckStats.percent = Math.min(100, Math.round((currentDeckStats.evaluated / currentDeckStats.total) * 100));
        updateDashboardStats(currentDeckStats);
      }

      // Atualização imediata dos contadores do cabeçalho
      if (status === "conhecido") {
        const el = document.getElementById("stat-known");
        if (el) el.innerText = parseInt(el.innerText || "0", 10) + 1;
      } else if (status === "desconhecido") {
        const el = document.getElementById("stat-unknown");
        if (el) el.innerText = parseInt(el.innerText || "0", 10) + 1;
      } else if (status === "duvida") {
        const el = document.getElementById("stat-doubt");
        if (el) el.innerText = parseInt(el.innerText || "0", 10) + 1;
      }

      // Atualização imediata da Fila do Anki e feedback ao usuário
      if (status === "desconhecido" || status === "duvida") {
        const gapEl = document.getElementById("header-gap-count");
        if (gapEl) {
          const cur = parseInt(gapEl.innerText || "0", 10) + 1;
          gapEl.innerText = cur;
          gapEl.style.display = "inline-block";
        }
        const actionLabel = status === "desconhecido" ? "Não Sei" : "Dúvida";
        showToast(`📦 "${item.word}" (${actionLabel}) adicionado à Fila do Anki!`);
      }

      // Salva no histórico para possibilitar Desfazer/Voltar (Tecla Z / Backspace)
      focusReviewHistory.push({
        item: JSON.parse(JSON.stringify(item)),
        index: currentIndex,
        exampleIndex: currentExampleIndex,
        evaluatedStatus: status,
        previousUserStatus: item.user_status || null,
        previousStats: currentDeckStats ? JSON.parse(JSON.stringify(currentDeckStats)) : null
      });
      updateUndoButtonState();

      // Próxima carta instantaneamente (Zero delay)
      currentIndex++;
      if (currentIndex >= currentWords.length) {
        const statusFilter = document.getElementById("select-status").value;
        const nextOffset = (statusFilter === "pending") ? 0 : (currentBatchOffset + batchLimit);
        loadWords(nextOffset);
      } else {
        renderCurrentFocusCard();
      }

      // Envio em background
      try {
        const res = await fetch("/api/evaluate", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload)
        });
        const evalRes = await res.json();
        if (evalRes && evalRes.deck_stats) {
          currentDeckStats = evalRes.deck_stats;
          updateDashboardStats(currentDeckStats);
        }
        fetchStatus();
      } catch (err) {
        console.error("Erro ao salvar avaliação:", err);
      }
    }

    function updateUndoButtonState() {
      const btn = document.getElementById("btn-undo-card");
      if (!btn) return;
      if (focusReviewHistory && focusReviewHistory.length > 0) {
        btn.removeAttribute("disabled");
        const prevWord = focusReviewHistory[focusReviewHistory.length - 1].item.word;
        btn.title = `Voltar para "${prevWord}" e desfazer avaliação (Tecla Z, Backspace ou Ctrl+Z)`;
      } else {
        btn.setAttribute("disabled", "true");
        btn.title = "Nenhuma carta anterior para voltar";
      }
    }

    async function undoLastEvaluation() {
      if (!focusReviewHistory || focusReviewHistory.length === 0) {
        showToast("Nenhuma carta anterior para voltar.", false);
        return;
      }

      const last = focusReviewHistory.pop();
      updateUndoButtonState();

      // Feedback tátil háptico em smartphones/tablets
      if (window.navigator && window.navigator.vibrate) {
        try { window.navigator.vibrate(22); } catch (e) {}
      }

      // 1. Reverter contadores locais imediatamente (Zero lag)
      if (last.evaluatedStatus === "conhecido") {
        const el = document.getElementById("stat-known");
        if (el && parseInt(el.innerText || "0", 10) > 0) {
          el.innerText = parseInt(el.innerText, 10) - 1;
        }
      } else if (last.evaluatedStatus === "desconhecido") {
        const el = document.getElementById("stat-unknown");
        if (el && parseInt(el.innerText || "0", 10) > 0) {
          el.innerText = parseInt(el.innerText, 10) - 1;
        }
        const gapEl = document.getElementById("header-gap-count");
        if (gapEl && parseInt(gapEl.innerText || "0", 10) > 0) {
          const val = parseInt(gapEl.innerText, 10) - 1;
          gapEl.innerText = val;
          if (val === 0) gapEl.style.display = "none";
        }
      } else if (last.evaluatedStatus === "duvida") {
        const el = document.getElementById("stat-doubt");
        if (el && parseInt(el.innerText || "0", 10) > 0) {
          el.innerText = parseInt(el.innerText, 10) - 1;
        }
        const gapEl = document.getElementById("header-gap-count");
        if (gapEl && parseInt(gapEl.innerText || "0", 10) > 0) {
          const val = parseInt(gapEl.innerText, 10) - 1;
          gapEl.innerText = val;
          if (val === 0) gapEl.style.display = "none";
        }
      }

      if (last.previousStats) {
        currentDeckStats = last.previousStats;
        updateDashboardStats(currentDeckStats);
      } else if (currentDeckStats) {
        currentDeckStats.evaluated = Math.max(0, currentDeckStats.evaluated - 1);
        currentDeckStats.remaining++;
        currentDeckStats.percent = Math.min(100, Math.round((currentDeckStats.evaluated / currentDeckStats.total) * 100));
        updateDashboardStats(currentDeckStats);
      }

      // 2. Reposicionar ponteiro da lista
      if (last.index < currentWords.length && currentWords[last.index] && currentWords[last.index].id === last.item.id) {
        currentIndex = last.index;
      } else {
        currentWords.splice(currentIndex, 0, last.item);
      }
      currentExampleIndex = last.exampleIndex || 0;

      // 3. Renderizar imediatamente a carta desfeita
      renderCurrentFocusCard();
      showToast(`↩️ Voltou para "${last.item.word}". Avaliação anterior desfeita! Escolha a nova resposta.`, true);

      // 4. Sincronizar reversão com o servidor em background
      try {
        const subdeckVal = document.getElementById("select-subdeck").value;
        const res = await fetch("/api/revert-evaluate", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            word: last.item.word,
            id: last.item.id,
            previous_status: last.previousUserStatus,
            subdeck: subdeckVal
          })
        });
        const evalRes = await res.json();
        if (evalRes && evalRes.deck_stats) {
          currentDeckStats = evalRes.deck_stats;
          updateDashboardStats(currentDeckStats);
        }
        fetchStatus();
      } catch (err) {
        console.error("Erro ao sincronizar reversão com servidor:", err);
      }
    }

    function skipCurrent() {
      if (currentIndex < currentWords.length - 1) {
        currentIndex++;
        renderCurrentFocusCard();
      } else {
        loadWords(currentBatchOffset + batchLimit);
      }
    }

    function markBatchRemainingAsKnown() {
      if (!currentWords || currentWords.length === 0) {
        showToast("Nenhuma palavra carregada neste lote.", false);
        return;
      }

      let markedCount = 0;
      currentWords.forEach(item => {
        // Preserva o que o usuário já marcou como desconhecido ou dúvida neste lote!
        if (batchLocalStates[item.id] !== "desconhecido" && batchLocalStates[item.id] !== "duvida") {
          batchLocalStates[item.id] = "conhecido";
          markedCount++;
        }
      });

      // Atualiza visualmente as caixas (pills) na tabela
      const rows = document.querySelectorAll("#batch-table-body tr");
      rows.forEach((tr, idx) => {
        const item = currentWords[idx];
        if (item && batchLocalStates[item.id] === "conhecido") {
          const group = tr.querySelector(".status-toggle-group");
          if (group) {
            const btns = group.querySelectorAll(".pill-btn");
            btns[0].classList.add("active-known");
            btns[1].classList.remove("active-unknown");
            btns[2].classList.remove("active-doubt");
          }
        }
      });

      // Se o usuário estiver no Modo Foco, alterna para o Modo Grade para que veja as caixas marcadas
      const isFocusView = document.getElementById("view-focus").style.display !== "none";
      if (isFocusView) {
        switchView("batch");
      }

      showToast(`✓ ${markedCount} caixas marcadas como Conhecidas! Revise e clique em "Salvar Lote e Próxima Página".`);

      // Destaque visual no botão de salvar para o usuário ver onde clicar
      const saveBtn = document.querySelector(".btn-batch-save");
      if (saveBtn) {
        saveBtn.style.animation = "none";
        saveBtn.offsetHeight; // trigger reflow
        saveBtn.style.animation = "pulseSave 1.2s ease 2";
      }
    }

    function advanceToNextSubdeck() {
      const select = document.getElementById("select-subdeck");
      const currentIdx = select.selectedIndex;
      if (currentIdx < select.options.length - 1) {
        select.selectedIndex = currentIdx + 1;
        onSubdeckChange();
        showToast(`🚀 Carregando ${select.options[select.selectedIndex].text}...`);
      }
    }

    function cycleExample() {
      if (!currentWords || currentIndex >= currentWords.length) return;
      const item = currentWords[currentIndex];
      const sentences = getWordSentences(item);
      if (sentences.length <= 1) {
        showToast("Esta palavra só possui 1 frase de exemplo disponível no momento.", false);
        return;
      }

      currentExampleIndex = (currentExampleIndex + 1) % sentences.length;
      const searchVal = document.getElementById("input-search").value.trim();
      displayExample(sentences, currentExampleIndex, item, searchVal);
      const chosen = sentences[currentExampleIndex];
      showToast(`Frase ${currentExampleIndex + 1} de ${sentences.length} (${chosen.source})`);
    }

    async function addCustomWord(term) {
      if (!term || !term.trim()) return;
      const phrase = prompt(`Digite uma frase em inglês onde você viu ou ouviu '${term}':`, `I encountered '${term}' in my daily routine.`);
      if (phrase === null) return;
      const defPt = prompt(`Tradução ou significado em português de '${term}':`, term);
      if (defPt === null) return;

      try {
        const res = await fetch("/api/evaluate", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            word: term.trim(),
            id: `${term.trim().toLowerCase()}_custom_${Date.now()}`,
            pos: "custom",
            definition_en: phrase.trim(),
            definition_pt: defPt.trim(),
            example_1: phrase.trim(),
            status: "desconhecido"
          })
        });
        const data = await res.json();
        if (data.success) {
          showToast(`🌟 '${term.trim()}' adicionado aos seus Gaps do Anki!`);
          fetchStatus();
          document.getElementById("input-search").value = "";
          reloadWords();
        }
      } catch (err) {
        showToast("Erro ao adicionar palavra customizada.", false);
      }
    }

    async function flagIntruderWord() {
      if (!currentWords || currentIndex >= currentWords.length) return;
      const item = currentWords[currentIndex];
      
      const intruder = prompt(`Frase: "${document.getElementById("focus-example").innerText}"\n\nDigite qual palavra desconhecida você encontrou nesta frase para registrá-la como Gap I+1:`);
      if (!intruder || !intruder.trim()) return;

      try {
        const res = await fetch("/api/flag-intruder", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            intruder: intruder.trim(),
            target_word: item.word
          })
        });
        const data = await res.json();
        if (data.success) {
          showToast(`🚩 Palavra '${intruder.trim()}' registrada como Gap de Ouro!`);
          fetchStatus();
          if (item.example_2) cycleExample();
        }
      } catch (err) {
        showToast("Erro ao registrar palavra intrusa.", false);
      }
    }

    // ==========================================
    // RENDERIZAÇÃO DO MODO GRADE EM LOTE
    // ==========================================
    let batchRenderToken = 0;

    function stripUiEmojis(str) {
      return String(str || "").replace(/[\u{1F300}-\u{1FAFF}\u2600-\u27BF\uFE0F]/gu, "").replace(/\s{2,}/g, " ").trim();
    }

    function shortDeckLabel(subdeck) {
      const s = String(subdeck || "").trim();
      if (s.startsWith("media:")) return "OBRA";
      return s.toUpperCase();
    }

    async function hydrateBatchTranslations(words, renderToken) {
      const jobs = [];
      words.forEach((item, idx) => {
        if (!item.definition_pt && item.definition_en) {
          jobs.push({ type: "def", idx, item, text: item.definition_en });
        }
        if (!item.example_1_pt && item.example_1) {
          jobs.push({ type: "ex", idx, item, text: item.example_1 });
        }
      });
      if (!jobs.length) return;

      const concurrency = 4;
      let cursor = 0;
      async function worker() {
        while (cursor < jobs.length) {
          if (renderToken !== batchRenderToken) return;
          const job = jobs[cursor++];
          try {
            const payload = job.type === "ex"
              ? { text: job.text, word: job.item.word }
              : { text: job.text };
            const res = await fetch("/api/translate", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify(payload)
            });
            if (renderToken !== batchRenderToken) return;
            const data = await res.json();
            const translated = (data && (data.translation || data.translated)) ? (data.translation || data.translated) : "";
            if (!translated) continue;
            if (job.type === "def") {
              job.item.definition_pt = translated;
              const el = document.getElementById(`batch-def-pt-${job.idx}`);
              if (el) {
                el.classList.remove("pending-tx");
                el.innerHTML = formatDefinitionHtml(translated);
              }
            } else {
              job.item.example_1_pt = translated;
              const el = document.getElementById(`batch-ex-pt-${job.idx}`);
              if (el) {
                el.classList.remove("pending-tx");
                el.innerHTML = formatPortugueseSentence(translated, job.item.word, job.item.definition_pt, job.item.example_1 || "");
              }
            }
          } catch (_) {}
        }
      }
      await Promise.all(Array.from({ length: Math.min(concurrency, jobs.length) }, () => worker()));
    }

    function renderBatchTable(total) {
      const tbody = document.getElementById("batch-table-body");
      tbody.innerHTML = "";
      batchLocalStates = {};
      const myToken = ++batchRenderToken;
      const searchVal = document.getElementById("input-search").value.trim();

      const markBtn = document.getElementById("btn-mark-batch-remaining");
      const markBtnBottom = document.getElementById("btn-mark-batch-remaining-bottom");
      if (currentWords) {
        const lbl = `Marcar Todas (${currentWords.length})`;
        if (markBtn) markBtn.textContent = lbl;
        if (markBtnBottom) markBtnBottom.textContent = lbl;
      }

      if (!currentWords || currentWords.length === 0) {
        const tr = document.createElement("tr");
        if (searchVal) {
          tr.innerHTML = `
            <td colspan="4" style="text-align:center; padding: 35px 20px; color: var(--muted);">
              <div style="font-size: 15px; font-weight: 600; color: var(--text); margin-bottom: 8px;">Nenhuma ocorrência encontrada para "${escapeHtmlSafe(searchVal)}" em 66.000 frases.</div>
              <div style="font-size: 13px; color: var(--dim); margin-bottom: 14px;">Você pode adicionar este vocábulo diretamente aos seus Gaps.</div>
              <button type="button" class="btn-batch-action btn-batch-save" onclick="addCustomWord('${searchVal.replace(/'/g, "\\'")}')">+ Adicionar "${escapeHtmlSafe(searchVal)}" como Gap i+1</button>
            </td>
          `;
        } else {
          tr.innerHTML = `<td colspan="4" style="text-align:center; padding: 25px; color: var(--muted);">Nenhum termo pendente neste filtro.</td>`;
        }
        tbody.appendChild(tr);
        document.getElementById("batch-pagination-info").innerText = `0 resultados`;
        return;
      }

      currentWords.forEach((item, idx) => {
        batchLocalStates[item.id] = item.status || "pending";
        const tr = document.createElement("tr");

        const isKnown = batchLocalStates[item.id] === "conhecido";
        const isUnknown = batchLocalStates[item.id] === "desconhecido";
        const isDoubt = batchLocalStates[item.id] === "duvida";

        const fcBadge = item.false_cognate ? `<span class="badge-false-friend" style="font-size:10px; padding:1px 6px;" title="${escapeHtmlSafe(item.false_cognate)}">Falso Amigo</span>` : '';
        const cleanTheme = stripUiEmojis(item.theme || "Geral");
        const themeBadge = `<span class="pos-badge" style="font-size:10px; padding:1px 6px; margin-bottom:5px;">${escapeHtmlSafe(cleanTheme)}</span>`;
        const deckBadge = `<span class="subdeck-badge" style="font-size:10px; padding:1px 6px;">${escapeHtmlSafe(shortDeckLabel(item.subdeck))}</span>`;
        const ipaBlock = (item.ipa || item.audio_url)
          ? `<div class="batch-ipa-row">
              ${item.ipa ? `<span>/${escapeHtmlSafe(item.ipa)}/</span>` : ''}
              ${item.audio_url ? `<button type="button" class="pill-btn" style="padding:2px 7px; font-size:10px;" onclick="playAudioUrl('${item.audio_url}')">Ouvir</button>` : ''}
            </div>`
          : '';

        const defPtHtml = item.definition_pt
          ? `<div id="batch-def-pt-${idx}" class="batch-def-pt">${formatDefinitionHtml(item.definition_pt)}</div>`
          : (item.definition_en ? `<div id="batch-def-pt-${idx}" class="batch-def-pt pending-tx">Traduzindo definição...</div>` : '');

        const exPtHtml = item.example_1_pt
          ? `<div id="batch-ex-pt-${idx}" class="batch-ex-pt">${formatPortugueseSentence(item.example_1_pt, item.word, item.definition_pt, item.example_1 || "")}</div>`
          : (item.example_1 ? `<div id="batch-ex-pt-${idx}" class="batch-ex-pt pending-tx">Traduzindo frase...</div>` : '');

        tr.innerHTML = `
          <td>
            <div class="batch-word-title">${escapeHtmlSafe(item.word)}</div>
            <div class="batch-word-meta">
              ${deckBadge}
              <span class="pos-badge" style="font-size:10px; padding:1px 6px;">${escapeHtmlSafe(item.pos || 'term')}</span>
              ${fcBadge}
            </div>
            ${ipaBlock}
          </td>
          <td>
            <div class="batch-def-en">${formatDefinitionHtml(item.definition_en)}</div>
            ${defPtHtml}
          </td>
          <td>
            <div style="display:flex; align-items:center; gap:5px; flex-wrap:wrap; margin-bottom:4px;">
              ${themeBadge}
              ${item.has_mairo ? `<span class="pos-badge" style="color: var(--purple); font-size: 10px; padding: 1px 6px;">${item.total_sentences} frases</span>` : ''}
            </div>
            <div class="batch-ex-en">${highlightWordInSentence(item.example_1 || '—', item.word, searchVal)}</div>
            ${exPtHtml}
          </td>
          <td style="text-align: center; white-space: nowrap;">
            <div class="status-toggle-group">
              <button type="button" class="pill-btn st-known ${isKnown ? 'active-known' : ''}" title="Conheço" onclick="setRowStatus('${item.id}', 'conhecido', this)"><span class="st-dot"></span>Conheço</button>
              <button type="button" class="pill-btn st-doubt ${isDoubt ? 'active-doubt' : ''}" title="Dúvida" onclick="setRowStatus('${item.id}', 'duvida', this)"><span class="st-dot"></span>Dúvida</button>
              <button type="button" class="pill-btn st-unknown ${isUnknown ? 'active-unknown' : ''}" title="Não Sei (Gap)" onclick="setRowStatus('${item.id}', 'desconhecido', this)"><span class="st-dot"></span>Não Sei</button>
            </div>
          </td>
        `;
        tbody.appendChild(tr);
      });

      const pageNum = Math.floor(currentBatchOffset / batchLimit) + 1;
      const totalPages = Math.ceil(total / batchLimit) || 1;
      document.getElementById("batch-pagination-info").innerText = `Página ${pageNum} de ${totalPages} (${total} termos encontrados)`;

      // Hidrata traduções em português faltantes em background e atualiza a tabela ao vivo
      hydrateBatchTranslations(currentWords, myToken);
    }

    function playAudioUrl(url) {
      new Audio(url).play().catch(e => console.log("Áudio bloqueado:", e));
    }

    function setRowStatus(id, status, btnElement) {
      batchLocalStates[id] = status;
      const group = btnElement.parentElement;
      group.querySelectorAll(".pill-btn").forEach(b => {
        b.classList.remove("active-known", "active-unknown", "active-doubt");
      });
      if (status === "conhecido") btnElement.classList.add("active-known");
      if (status === "desconhecido") btnElement.classList.add("active-unknown");
      if (status === "duvida") btnElement.classList.add("active-doubt");
    }

    function batchMarkAllKnown() {
      markBatchRemainingAsKnown();
    }

    async function saveBatchEvaluations() {
      const itemsToSave = [];
      currentWords.forEach(item => {
        const st = batchLocalStates[item.id];
        if (st && st !== "pending") {
          itemsToSave.push({
            id: item.id,
            word: item.word,
            pos: item.pos,
            definition_en: item.definition_en,
            definition_pt: item.definition_pt,
            example_1: item.example_1,
            status: st
          });
        }
      });

      if (itemsToSave.length === 0) {
        showToast("Nenhuma alteração a salvar.");
        nextBatchPage();
        return;
      }

      showToast(`💾 Salvando ${itemsToSave.length} palavras do lote...`);

      const subdeckVal = document.getElementById("select-subdeck").value;
      try {
        const res = await fetch("/api/batch-evaluate", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ items: itemsToSave, subdeck: subdeckVal })
        });
        const data = await res.json();
        if (data && data.deck_stats) {
          currentDeckStats = data.deck_stats;
          updateDashboardStats(currentDeckStats);
        }
        fetchStatus();
        showToast(`✓ Salvas ${itemsToSave.length} palavras! Próximo lote carregado.`);
        nextBatchPage();
        try { window.scrollTo({ top: 0, behavior: "smooth" }); } catch (_) { window.scrollTo(0, 0); }
      } catch (err) {
        console.error("Erro ao salvar lote:", err);
        showToast("Erro ao salvar lote.", false);
      }
    }

    function nextBatchPage() {
      const statusFilter = document.getElementById("select-status").value;
      if (statusFilter === "pending") {
        currentBatchOffset = 0;
      } else {
        currentBatchOffset += batchLimit;
      }
      loadWords(currentBatchOffset);
    }

    function prevBatchPage() {
      if (currentBatchOffset >= batchLimit) {
        currentBatchOffset -= batchLimit;
        loadWords(currentBatchOffset);
      }
    }

    // ==========================================
    // RENDERIZAÇÃO DA FILA DE GAPS DO ANKI
    // ==========================================
    async function loadGapsView() {
      try {
        const res = await fetch("/api/gaps");
        const data = await res.json();
        const tbody = document.getElementById("gaps-table-body");
        tbody.innerHTML = "";

        if (document.getElementById("gaps-stat-ready")) {
          document.getElementById("gaps-stat-ready").innerText = data.ready_count || 0;
          document.getElementById("gaps-stat-waiting").innerText = data.waiting_count || 0;
          document.getElementById("gaps-stat-injected").innerText = data.injected_count || 0;
        }

        window.currentReadyGapsCount = data.ready_count || 0;
        updateInjectButtonLabel();

        const gapEl = document.getElementById("header-gap-count");
        if (gapEl) {
          gapEl.innerText = data.ready_count || 0;
          gapEl.style.display = (data.ready_count || 0) > 0 ? "inline-block" : "none";
        }

        if (!data.gaps || data.gaps.length === 0) {
          tbody.innerHTML = `<tr><td colspan="6" style="text-align: center; color: var(--text-dim); padding: 30px;">Nenhum gap registrado ainda. Continue triando no Modo Foco ou Grade!</td></tr>`;
          return;
        }

        data.gaps.forEach(g => {
          const tr = document.createElement("tr");

          const prioLabel = g.priority_label || (g.subdeck ? `★ Top ${g.subdeck.toUpperCase()}` : 'Top 01K');
          let prioStyle = "background: rgba(99, 102, 241, 0.15); color: #818cf8; border: 1px solid rgba(99, 102, 241, 0.3);";
          if (g.subdeck === "01k" || g.importance_prio === 1) {
            prioStyle = "background: rgba(245, 158, 11, 0.15); color: #fbbf24; border: 1px solid rgba(245, 158, 11, 0.35);";
          } else if (g.subdeck === "02k" || g.importance_prio === 2) {
            prioStyle = "background: rgba(56, 189, 248, 0.15); color: #38bdf8; border: 1px solid rgba(56, 189, 248, 0.3);";
          }
          const prioBadge = `<span style="display:inline-block; padding: 3px 8px; border-radius: 6px; font-weight: 700; font-size: 11px; ${prioStyle}">${prioLabel}</span>`;

          let statusBadge = "";
          if (g.status_label === "injetado" || g.card_id) {
            statusBadge = `<span style="display:inline-block; padding: 4px 10px; border-radius: 999px; background: rgba(56, 189, 248, 0.15); color: #38bdf8; font-weight: 700; font-size: 11px; border: 1px solid rgba(56, 189, 248, 0.3);">✓ Estudo Ativo</span>`;
          } else if (g.status_label === "pronto") {
            statusBadge = `<span style="display:inline-block; padding: 4px 10px; border-radius: 999px; background: rgba(16, 185, 129, 0.15); color: #34d399; font-weight: 700; font-size: 11px; border: 1px solid rgba(16, 185, 129, 0.3);">🚀 Pronto p/ Injetar</span>`;
          } else {
            statusBadge = `<span style="display:inline-block; padding: 4px 10px; border-radius: 999px; background: rgba(245, 158, 11, 0.15); color: #fbbf24; font-weight: 700; font-size: 11px; border: 1px solid rgba(245, 158, 11, 0.3);">⏳ Aguardando Frase i+1</span>`;
          }

          let typeBadge = "";
          if (g.status === "duvida") {
            typeBadge = `<span style="display:inline-block; margin-left: 6px; padding: 2px 7px; border-radius: 6px; background: rgba(245, 158, 11, 0.2); color: #fbbf24; font-size: 11px; font-weight: 600;">🟡 Dúvida</span>`;
          } else if (g.status === "desconhecido") {
            typeBadge = `<span style="display:inline-block; margin-left: 6px; padding: 2px 7px; border-radius: 6px; background: rgba(239, 68, 68, 0.2); color: #f87171; font-size: 11px; font-weight: 600;">🔴 Não Sei</span>`;
          }

          const hasValidPhrase = g.has_sentence && g.frase;
          let iLevelBadge = "";
          if (g.is_strict_i1) {
            iLevelBadge = `<span style="display:inline-block; margin-left: 6px; padding: 2px 7px; border-radius: 6px; background: rgba(16, 185, 129, 0.2); color: #34d399; font-size: 10px; font-weight: 700; border: 1px solid rgba(16, 185, 129, 0.35);">✓ i+1 Puro</span>`;
          } else if (g.extra_unknowns_count > 0) {
            const badWords = (g.extra_unknowns || []).slice(0, 3).join(", ");
            iLevelBadge = `<span style="display:inline-block; margin-left: 6px; padding: 2px 7px; border-radius: 6px; background: rgba(239, 68, 68, 0.2); color: #f87171; font-size: 10px; font-weight: 700; border: 1px solid rgba(239, 68, 68, 0.35);" title="Palavras desconhecidas extras: ${(g.extra_unknowns || []).join(', ')}">⚠️ ${g.i_level || 'i+2+'} (${badWords})</span>`;
          }

          const phraseHtml = hasValidPhrase 
            ? `<div><span style="font-style: italic; color: #e2e8f0;">"${g.frase}"</span>${iLevelBadge}</div>`
            : (g.frase 
                ? `<div><span style="font-style: italic; color: #94a3b8;">"${g.frase}"</span>${iLevelBadge}<div style="color: #f87171; font-size: 11px; margin-top: 3px;">⚠️ Não é i+1 puro (requer curadoria)</div></div>`
                : `<span style="font-style: italic; color: #64748b; font-size: 12px;">(Aguardando frase autêntica no acervo)</span>`);

          const defPtHtml = g.definicao_pt ? `<div style="color: #10b981; font-size: 12px; margin-top: 2px;">${formatDefinitionHtml(g.definicao_pt)}</div>` : "";
          const defHtml = g.has_def 
            ? `<div style="color: #f1f5f9;">${formatDefinitionHtml(g.definicao)}</div>${defPtHtml}`
            : `<div style="color: #fbbf24; font-style: italic; font-size: 13px;">(Aguardando definição pronta)</div>`;

          tr.innerHTML = `
            <td>${prioBadge}</td>
            <td><b style="color: #ffffff; font-family: var(--font-heading); font-size: 15px;">${g.termo_display || g.termo}</b>${typeBadge}</td>
            <td><span class="pos-badge">${g.pos || 'geral'}</span></td>
            <td>${defHtml}</td>
            <td>${phraseHtml}</td>
            <td>${statusBadge}</td>
          `;
          tbody.appendChild(tr);
        });
      } catch (err) {
        console.error("Erro ao carregar gaps:", err);
      }
    }

    function updateInjectButtonLabel() {
      const sel = document.getElementById("select-inject-qty");
      const btn = document.getElementById("btn-inject-anki-view");
      if (!btn) return;
      const ready = window.currentReadyGapsCount || 0;
      btn.disabled = ready === 0;
      btn.style.opacity = ready === 0 ? "0.5" : "1";

      if (!sel) return;
      const val = sel.value;
      if (val === "all") {
        btn.innerHTML = `🚀 Injetar Todas as Prontas (${ready})`;
      } else {
        const qty = parseInt(val, 10);
        const toInject = Math.min(qty, ready);
        btn.innerHTML = `🚀 Injetar ${toInject > 0 ? toInject : qty} Mais Importantes`;
      }
    }

    async function enrichAllGaps() {
      const spinner = document.getElementById("enrich-spinner");
      if (spinner) spinner.style.display = "inline";
      showToast("🔍 Buscando frases e definições no acervo (Mairo Vergara e MWLD)...");

      try {
        const res = await fetch("/api/enrich-gaps", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({})
        });
        const data = await res.json();
        if (data.success) {
          showToast(`✓ ${data.message || 'Termos enriquecidos com sucesso!'}`);
          loadGapsView();
          fetchStatus();
        } else {
          showToast(`Erro ao enriquecer: ${data.error || 'Falha'}`, false);
        }
      } catch (err) {
        showToast("Erro na requisição de enriquecimento.", false);
      } finally {
        if (spinner) spinner.style.display = "none";
      }
    }

    async function syncWithCloud() {
      const btn = document.getElementById("btn-header-sync");
      const lbl = document.getElementById("sync-status-label");
      if (btn) btn.disabled = true;
      if (lbl) lbl.innerText = "...";
      showToast("Sincronizando mapa de vocabulario com Google Cloud Run...");
      try {
        const res = await fetch("/api/sync-cloud", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({})
        });
        const data = await res.json();
        if (data.success) {
          showToast(data.message || "Sincronizacao concluida com sucesso!");
          await fetchStatus();
          if (document.getElementById("view-gaps") && document.getElementById("view-gaps").style.display !== "none") {
            loadGapsView();
          } else {
            loadWords(currentBatchOffset);
          }
        } else {
          showToast(data.message || "Erro ao sincronizar com a nuvem.", false);
        }
      } catch (err) {
        showToast("Falha de rede ao sincronizar com a nuvem.", false);
      } finally {
        if (btn) btn.disabled = false;
        if (lbl) lbl.innerText = "Nuvem";
      }
    }

    // ==========================================
    // INJEÇÃO NO ANKI & SINCRONIZAÇÃO
    // ==========================================
    async function injectSelectedGapsToAnki() {
      const btnView = document.getElementById("btn-inject-anki-view");
      const sel = document.getElementById("select-inject-qty");
      const qty = sel ? sel.value : "10";

      if (btnView) { btnView.disabled = true; btnView.style.opacity = "0.6"; }
      showToast(`🚀 Injetando as palavras mais importantes no Anki e baixando áudios...`);

      try {
        const res = await fetch("/api/inject-anki", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ limit: qty })
        });
        const data = await res.json();
        if (data.success) {
          showToast(`🎉 ${data.message || 'Cartas injetadas e sincronizadas!'}`);
          fetchStatus();
          loadGapsView();
        } else {
          showToast(data.message || data.error || 'Falha ao injetar no Anki', false);
        }
      } catch (err) {
        showToast("Erro ao conectar com o AnkiConnect.", false);
      } finally {
        if (btnView) { btnView.disabled = false; btnView.style.opacity = "1"; }
        updateInjectButtonLabel();
      }
    }

    function injectAllGapsToAnki() {
      return injectSelectedGapsToAnki();
    }

    // ==========================================
    // CONTROLE DE TELAS (SWITCH VIEW)
    // ==========================================
    
    // ==========================================
    // LEXIS SUITE - MODULES & LISTENING STUDIO LOGIC
    // ==========================================
    

    // ==========================================
    // LEXIS SUITE - MODULES & LISTENING STUDIO LOGIC (IMAGE 1 REPLICA)
    // ==========================================
    const moduleNamesMap = {
      vocab: { name: "Estudar", sub: "/ Modo Foco e Grade", color: "var(--cyan)" },
      listening: { name: "Estudar", sub: "/ Listening", color: "var(--purple)" },
      library: { name: "Biblioteca", sub: "/ Materiais", color: "var(--purple)" },
      anki: { name: "Anki", sub: "/ Fila e Injeção SRS", color: "var(--amber)" },
      analytics: { name: "Progresso", sub: "/ Cobertura CEFR e Obras", color: "var(--blue)" }
    };

    let lastStudyMode = 'vocab';
    let lastListeningMode = 'video';
    try {
      const saved = localStorage.getItem('lexis_study_mode');
      if (['vocab', 'listening', 'immersion'].includes(saved)) lastStudyMode = saved;
      if (localStorage.getItem('lexis_listening_mode') === 'audio') lastListeningMode = 'audio';
    } catch (_) {}

    function syncStudyNavigation(mode) {
      lastStudyMode = mode;
      try { localStorage.setItem('lexis_study_mode', mode); } catch (_) {}
      document.querySelectorAll('[data-study]').forEach(button => {
        button.classList.toggle('active', button.dataset.study === mode);
        button.setAttribute('aria-pressed', String(button.dataset.study === mode));
      });
    }

    function switchStudyMode(mode, listeningMode) {
      if (!['vocab', 'listening', 'immersion'].includes(mode)) return;
      if (mode === 'vocab') { switchModule('vocab'); return; }
      switchListeningSubmode(mode === 'immersion' ? 'podcast' : (listeningMode || lastListeningMode));
      switchModule('listening');
    }

    function switchModule(moduleName) {
      if (moduleName === 'study') { switchStudyMode(lastStudyMode); return; }
      if (moduleName === 'media') moduleName = 'library';
      const target = document.getElementById('view-module-' + moduleName);
      if (!target) return;
      pauseListeningMedia();
      document.querySelectorAll('.module-view').forEach(view => {
        const active = view === target;
        view.style.display = active ? 'block' : 'none';
        view.classList.toggle('active', active);
      });
      document.querySelectorAll('.topbar .tab, .bottom-nav .tab').forEach(btn => {
        const active = btn.dataset.module === (['vocab', 'listening'].includes(moduleName) ? 'study' : moduleName);
        btn.classList.toggle('active', active);
        btn.setAttribute('aria-current', active ? 'page' : 'false');
      });
      document.getElementById('study-navigation').hidden = !['vocab', 'listening'].includes(moduleName);
      if (moduleName === 'vocab') syncStudyNavigation('vocab');
      if (moduleName === 'listening') syncStudyNavigation(selectedListeningSubmode === 'podcast' ? 'immersion' : 'listening');
      if (moduleName === 'library') {
        loadMediaDecksList();
        if (typeof loadLibraryVideos === 'function') loadLibraryVideos();
        if (typeof loadLibraryAudios === 'function') loadLibraryAudios();
      }
      const skipLink = document.querySelector('.skip-link');
      if (skipLink) skipLink.href = '#' + target.id;
      target.setAttribute('tabindex', '-1');
      const info = moduleNamesMap[moduleName];
      const crumbMod = document.getElementById('breadcrumb-module-name');
      const crumbSub = document.getElementById('breadcrumb-subview');
      if (crumbMod && info) { crumbMod.textContent = info.name; crumbMod.style.color = info.color; }
      if (crumbSub && info) {
        const subMap = { books: '/ Livros e Textos', video: '/ Vídeo Ditado', audio: '/ Escuta às Cegas', podcast: '/ Imersão Contínua' };
        crumbSub.textContent = moduleName === 'listening' ? (subMap[selectedListeningSubmode] || '/ Mídia') : info.sub;
      }
      if (moduleName === 'listening') {
        if (selectedListeningSubmode === 'books') {
          loadMediaDecksList();
        } else if (selectedListeningSubmode === 'video') {
          initYouTubePlayer();
          renderWordSlots(getCleanTargetTokens(document.getElementById('dictation-input').value));
        } else if (selectedListeningSubmode === 'podcast' && !podcastTracks.length) {
          loadImmersionPlaylist();
        }
      } else if (moduleName === 'anki') {
        loadAnkiHubModule();
      } else if (moduleName === 'analytics') {
        loadAnalyticsModule();
        loadMediaDecksList(true);
      }
    }

    // ==========================================
    // MODULE 5: MEDIA MINER (LIVROS, SERIES E COBERTURA 95%)
    // ==========================================
    let mediaUploadedFileName = "";
    let mediaUploadedFileB64 = "";
    let mediaDecksCache = [];
    let activeMediaDeck = null;
    let activeMediaPreviewTab = "words";

    function cleanMediaDisplayTitle(rawTitle) {
      return String(rawTitle || "Obra")
        .replace(/\([^)]*(z[\s\-]?lib|1lib|anna'?s|epub|pdf|oceanofpdf)[^)]*\)/gi, "")
        .replace(/\s{2,}/g, " ")
        .trim() || String(rawTitle || "Obra");
    }

    const DECK_PICKER_FREQ = [
      { id: "01k", tag: "01K", cefr: "A1/A2", title: "Top 1.000", desc: "Fundamentos essenciais" },
      { id: "02k", tag: "02K", cefr: "A2", title: "Top 2.000", desc: "Básico consolidado" },
      { id: "03k", tag: "03K", cefr: "B1", title: "Top 3.000", desc: "Intermediário operacional" },
      { id: "04k", tag: "04K", cefr: "B1+", title: "Top 4.000", desc: "Intermediário médio" },
      { id: "05k", tag: "05K", cefr: "B2", title: "Top 5.000", desc: "Intermediário superior" },
      { id: "06k", tag: "06K", cefr: "B2+", title: "Top 6.000", desc: "Avançado operacional" },
      { id: "07k", tag: "07K", cefr: "C1", title: "Top 7.000", desc: "Avançado culto" },
      { id: "08k", tag: "08K", cefr: "C1", title: "Top 8.000", desc: "Domínio formal" },
      { id: "09k", tag: "09K", cefr: "C1+", title: "Top 9.000", desc: "Acadêmico e técnico" },
      { id: "10k", tag: "10K", cefr: "C1/C2", title: "Top 10.000", desc: "Quase nativo" },
      { id: "all", tag: "66K", cefr: "GLOBAL", title: "Todos os Decks", desc: "Acervo completo MWLD" }
    ];

    const DECK_PICKER_CHUNKS = [
      { id: "pv-top150", tag: "PV 150", cefr: "A2–B2", title: "Top 150 Phrasal Verbs", desc: "Os verbos frasais mais usados na fala real" },
      { id: "pv-all", tag: "PV ALL", cefr: "B1–C2", title: "Phrasal Verbs · Completo", desc: "Acervo completo com 5.300+ combinações" },
      { id: "collocations", tag: "OXFORD", cefr: "B1–C1", title: "Collocations · Oxford", desc: "6.400+ combinações naturais de palavras" },
      { id: "idioms", tag: "IDIOMS", cefr: "B2–C2", title: "Idioms e Expressões", desc: "1.500+ expressões idiomáticas cotidianas" }
    ];

    let deckPickerCat = "freq";
    let deckProgressBySubdeck = {};

    function updateDeckPickerButton() {
      const sel = document.getElementById("select-subdeck");
      const tagEl = document.getElementById("deck-picker-tag");
      const titleEl = document.getElementById("deck-picker-title");
      if (!sel || !tagEl || !titleEl) return;
      const val = sel.value || "01k";

      const f = DECK_PICKER_FREQ.find(x => x.id === val);
      if (f) {
        tagEl.textContent = f.tag;
        titleEl.textContent = `${f.title} · ${f.cefr}`;
        return;
      }
      const c = DECK_PICKER_CHUNKS.find(x => x.id === val);
      if (c) {
        tagEl.textContent = c.tag;
        titleEl.textContent = c.title;
        return;
      }
      const m = mediaDecksCache.find(d => d.subdeck === val);
      if (m) {
        tagEl.textContent = "OBRA";
        titleEl.textContent = cleanMediaDisplayTitle(m.title);
        return;
      }
      tagEl.textContent = val.toUpperCase().slice(0, 6);
      titleEl.textContent = sel.options[sel.selectedIndex]?.textContent || val;
    }

    function toggleDeckPicker(forceOpen) {
      const pop = document.getElementById("deck-picker-popover");
      const btn = document.getElementById("btn-deck-picker");
      if (!pop || !btn) return;
      const isOpen = pop.style.display !== "none";
      const next = typeof forceOpen === "boolean" ? forceOpen : !isOpen;
      pop.style.display = next ? "block" : "none";
      btn.setAttribute("aria-expanded", String(next));
      if (next) {
        const cur = document.getElementById("select-subdeck")?.value || "01k";
        if (cur.startsWith("media:")) deckPickerCat = "media";
        else if (DECK_PICKER_CHUNKS.some(x => x.id === cur)) deckPickerCat = "chunks";
        else deckPickerCat = "freq";
        switchDeckPickerCat(deckPickerCat);
        const searchInput = document.getElementById("deck-picker-search");
        if (searchInput) setTimeout(() => searchInput.focus(), 10);
        if (!Object.keys(deckProgressBySubdeck).length) {
          fetch("/api/analytics").then(r => r.json()).then(d => {
            if (!d || !d.success) return;
            [...(d.cefr_bands || []), ...(d.structures_bands || [])].forEach(b => {
              deckProgressBySubdeck[b.subdeck] = b.percent || 0;
            });
            renderDeckPickerBody();
          }).catch(() => {});
        }
      } else if (isOpen) {
        btn.focus();
      }
    }

    function switchDeckPickerCat(cat) {
      deckPickerCat = cat || "freq";
      document.querySelectorAll(".dp-cat-btn").forEach(b => {
        b.classList.toggle("active", b.dataset.dpCat === deckPickerCat);
      });
      renderDeckPickerBody();
    }

    function selectDeckFromPicker(subdeckId) {
      const sel = document.getElementById("select-subdeck");
      if (sel) {
        sel.value = subdeckId;
      }
      updateDeckPickerButton();
      toggleDeckPicker(false);
      onSubdeckChange();
    }

    function renderDeckPickerBody() {
      const body = document.getElementById("deck-picker-body");
      if (!body) return;
      const cur = document.getElementById("select-subdeck")?.value || "01k";
      const q = (document.getElementById("deck-picker-search")?.value || "").trim().toLowerCase();

      if (deckPickerCat === "freq") {
        const list = DECK_PICKER_FREQ.filter(x => !q || `${x.tag} ${x.cefr} ${x.title} ${x.desc}`.toLowerCase().includes(q));
        body.innerHTML = `<div class="dp-grid-2">` + list.map(x => {
          const pct = deckProgressBySubdeck[x.id];
          const pctTxt = typeof pct === "number" ? `${pct}%` : x.cefr;
          return `<button type="button" class="dp-item ${cur === x.id ? 'selected' : ''}" onclick="selectDeckFromPicker('${x.id}')">
            <div class="dp-item-top">
              <strong>${x.tag} <span style="color: var(--cyan); font-weight: 600; font-size: 11px;">${x.cefr}</span></strong>
              <span class="tnum" style="font-family: var(--font-mono); font-size: 11px; color: var(--muted);">${pctTxt}</span>
            </div>
            <div class="dp-item-sub">${x.desc}</div>
            ${typeof pct === "number" ? `<div class="ana-track" style="height: 4px; margin-top: 2px;"><span style="width: ${pct}%; background: var(--color-known);"></span></div>` : ""}
          </button>`;
        }).join("") + `</div>`;
        return;
      }

      if (deckPickerCat === "chunks") {
        const list = DECK_PICKER_CHUNKS.filter(x => !q || `${x.tag} ${x.cefr} ${x.title} ${x.desc}`.toLowerCase().includes(q));
        body.innerHTML = `<div class="dp-list-1">` + list.map(x => {
          const pct = deckProgressBySubdeck[x.id];
          return `<button type="button" class="dp-item ${cur === x.id ? 'selected' : ''}" onclick="selectDeckFromPicker('${x.id}')">
            <div class="dp-item-top">
              <strong>${x.title}</strong>
              <span class="tnum" style="font-size: 11px; color: var(--cyan); font-weight: 600;">${typeof pct === "number" ? pct + "%" : x.cefr}</span>
            </div>
            <div class="dp-item-sub">${x.desc}</div>
          </button>`;
        }).join("") + `</div>`;
        return;
      }

      const obras = (mediaDecksCache || []).filter(d => !q || `${d.title} ${d.chapter_label}`.toLowerCase().includes(q));
      const itemsHtml = obras.length
        ? obras.map(d => {
            const cleanTitle = cleanMediaDisplayTitle(d.title);
            const liveCov = d.live ? d.live.live_coverage_pct : (d.stats ? d.stats.current_coverage_pct : 0);
            return `<button type="button" class="dp-item ${cur === d.subdeck ? 'selected' : ''}" onclick="selectDeckFromPicker('${escapeHtmlSafe(d.subdeck)}')">
              <div class="dp-item-top">
                <strong style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escapeHtmlSafe(cleanTitle)}</strong>
                <span class="tnum" style="font-size: 11px; color: var(--color-known); font-weight: 700; flex-shrink: 0;">${liveCov}% cob.</span>
              </div>
              <div class="dp-item-sub">${escapeHtmlSafe(d.chapter_label)} · ${d.stats ? d.stats.deck_size : 0} termos</div>
              <div class="ana-track" style="height: 4px; margin-top: 2px;"><span style="width: ${Math.min(100, liveCov)}%; background: var(--color-known);"></span></div>
            </button>`;
          }).join("")
        : `<div style="font-size: 12px; color: var(--muted); padding: 14px; text-align: center;">Nenhuma obra minerada ainda.</div>`;
      body.innerHTML = `<div class="dp-list-1">${itemsHtml}
        <button type="button" class="dictation-btn" style="justify-content: center; color: var(--color-known); margin-top: 4px;" onclick="toggleDeckPicker(false); switchModule('media');">+ Minerar Novo Livro, Série ou Texto</button>
      </div>`;
    }

    document.addEventListener("click", (ev) => {
      const wrap = document.getElementById("deck-picker-wrap");
      const pop = document.getElementById("deck-picker-popover");
      if (wrap && pop && pop.style.display !== "none" && !wrap.contains(ev.target)) {
        toggleDeckPicker(false);
      }
    });

    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") toggleDeckPicker(false);
    });

    function syncMediaDecksToSelect(decks) {
      const grp = document.getElementById("optgroup-media-decks");
      if (!grp) return;
      grp.innerHTML = "";
      (decks || []).forEach((d) => {
        const opt = document.createElement("option");
        opt.value = d.subdeck;
        const cov = (d.live && d.live.live_coverage_pct != null) ? d.live.live_coverage_pct : (d.stats ? d.stats.current_coverage_pct : 0);
        opt.textContent = `${cleanMediaDisplayTitle(d.title)} · ${d.chapter_label} (${cov}% cob.)`;
        grp.appendChild(opt);
      });
      const badge = document.getElementById("dp-media-badge");
      if (badge) {
        badge.textContent = String((decks || []).length);
        badge.style.display = (decks || []).length ? "inline-block" : "none";
      }
      updateDeckPickerButton();
    }

    async function onMediaFileSelected(event) {
      const file = event && event.target && event.target.files ? event.target.files[0] : null;
      if (!file) return;
      mediaUploadedFileName = file.name;
      const lbl = document.getElementById("media-file-label");
      const titleInput = document.getElementById("media-title-input");
      const typeSel = document.getElementById("media-type-select");
      if (lbl) lbl.textContent = `${file.name} (${Math.max(1, Math.round(file.size / 1024))} KB)`;
      if (titleInput && !titleInput.value.trim()) {
        titleInput.value = file.name.replace(/\.[^.]+$/, "").replace(/[_\-]+/g, " ").trim();
      }
      const lower = file.name.toLowerCase();
      if (typeSel) {
        if (lower.endsWith(".epub")) typeSel.value = "book";
        else if (lower.endsWith(".srt") || lower.endsWith(".vtt")) typeSel.value = "subtitle";
        else typeSel.value = "article";
      }

      const reader = new FileReader();
      reader.onload = async () => {
        mediaUploadedFileB64 = String(reader.result || "");
        const st = document.getElementById("media-mine-status");
        if (st) st.textContent = "Lendo estrutura e capítulos do arquivo...";
        try {
          const res = await fetch("/api/media-chapters", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ file_name: mediaUploadedFileName, file_b64: mediaUploadedFileB64 })
          });
          const data = await res.json();
          const wrap = document.getElementById("media-chapter-wrap");
          const sel = document.getElementById("media-chapter-select");
          if (data.success && data.chapters && data.chapters.length > 1 && wrap && sel) {
            sel.innerHTML = `<option value="all">Obra Completa (${data.chapters.length} capítulos)</option>` +
              data.chapters.map(c => `<option value="${c.index}">Cap. ${c.index} · ${escapeHtmlSafe(c.title)} (${c.word_count.toLocaleString("pt-BR")} palavras)</option>`).join("");
            wrap.style.display = "block";
            if (st) st.textContent = `${data.chapters.length} capítulos detectados. Escolha um capítulo ou a obra inteira e clique em Analisar.`;
          } else {
            if (wrap) wrap.style.display = "none";
            if (st) st.textContent = data.success ? "Arquivo pronto para mineração lexical." : (data.error || "Erro ao ler arquivo.");
          }
        } catch (_) {
          if (st) st.textContent = "Arquivo carregado. Clique em Analisar e Gerar Deck.";
        }
      };
      reader.readAsDataURL(file);
    }

    async function runMediaMine() {
      const btn = document.getElementById("btn-mine-media");
      const st = document.getElementById("media-mine-status");
      const title = (document.getElementById("media-title-input")?.value || "").trim();
      const mediaType = document.getElementById("media-type-select")?.value || "book";
      const maxWords = document.getElementById("media-max-words")?.value || "auto95";
      const text = (document.getElementById("media-text-input")?.value || "").trim();
      const chapWrap = document.getElementById("media-chapter-wrap");
      const chapIdx = (chapWrap && chapWrap.style.display !== "none")
        ? (document.getElementById("media-chapter-select")?.value || "all")
        : "all";

      if (!text && !mediaUploadedFileB64) {
        showToast("Envie um arquivo (.epub/.srt/.txt) ou cole um texto em inglês primeiro.", false);
        return;
      }

      if (btn) { btn.disabled = true; btn.textContent = "Minerando obra..."; }
      if (st) st.textContent = "Analisando frequência, expressões (Phrasal Verbs / Idioms) e cobertura 95%...";
      try {
        const res = await fetch("/api/media-mine", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            title,
            media_type: mediaType,
            max_words: maxWords,
            chapter_index: chapIdx,
            text,
            file_name: mediaUploadedFileName,
            file_b64: mediaUploadedFileB64
          })
        });
        const data = await res.json();
        if (!data.success || !data.deck) {
          showToast(data.error || "Falha ao minerar mídia.", false);
          if (st) st.textContent = data.error || "Falha na análise.";
          return;
        }
        activeMediaDeck = data.deck;
        renderMediaDeckDetail(data.deck);
        await loadMediaDecksList(true);
        showToast(`Deck '${data.deck.title}' gerado (${data.deck.stats.deck_size} termos).`);
        if (st) st.textContent = `Pronto! Cobertura atual ${data.deck.stats.current_coverage_pct}% -> ${data.deck.stats.projected_coverage_pct}% pós-deck.`;
      } catch (_) {
        showToast("Erro de rede ao minerar mídia.", false);
      } finally {
        if (btn) { btn.disabled = false; btn.textContent = "Analisar e Gerar Deck"; }
      }
    }

    async function loadMediaDecksList(silent = false) {
      try {
        const res = await fetch("/api/media-decks");
        const data = await res.json();
        if (!data || !data.success) return;
        mediaDecksCache = data.decks || [];
        syncMediaDecksToSelect(mediaDecksCache);

        const countEl = document.getElementById("media-library-count");
        if (countEl) countEl.textContent = `${mediaDecksCache.length} obra(s)`;

        const listEl = document.getElementById("media-decks-list");
        if (!listEl) return;
        if (!mediaDecksCache.length) {
          listEl.innerHTML = `<div style="font-size: 12px; color: var(--muted); padding: 14px; border: 1px dashed var(--line); border-radius: 10px; text-align: center;">Nenhuma mídia minerada ainda. Envie um livro (.epub) ou cole um trecho ao lado.</div>`;
          return;
        }

        listEl.innerHTML = mediaDecksCache.map((d) => {
          const isAct = activeMediaDeck && activeMediaDeck.slug === d.slug;
          const liveCov = d.live ? d.live.live_coverage_pct : (d.stats ? d.stats.current_coverage_pct : 0);
          const pctEval = d.live ? d.live.percent : 0;
          const totalChaps = Math.max(1, Number(d.total_chapters) || 1);
          const curChap = Math.max(1, Math.min(totalChaps, Number(d.current_chapter) || 1));
          const safeSlug = escapeHtmlSafe(d.slug);
          const idxHint = d.has_sentence_index
            ? `<span style="color: var(--color-known); font-size: 11px;">Índice anti-spoiler ativo</span>`
            : `<span style="color: var(--amber); font-size: 11px;">Re-envie o .epub em Livros &amp; Textos para ativar frases da obra (fallback neutro ativo)</span>`;
          return `<div class="media-deck-item ${isAct ? 'active' : ''}">
            <div style="display: flex; justify-content: space-between; align-items: flex-start; gap: 8px;">
              <div style="cursor: pointer;" onclick="selectMediaDeckBySlug('${safeSlug}')">
                <strong style="font-size: 13px; color: var(--text);">${escapeHtmlSafe(d.title)}</strong>
                <div style="font-size: 11px; color: var(--muted);">${escapeHtmlSafe(d.chapter_label)} · ${d.stats.deck_size} termos</div>
              </div>
              <span class="cefr-badge tnum">${liveCov}% cob.</span>
            </div>
            <div class="ana-track"><span style="width: ${pctEval}%; background: var(--color-known);"></span></div>
            <div style="display: flex; justify-content: space-between; align-items: center; gap: 6px; flex-wrap: wrap;">
              <div style="display: flex; gap: 6px;">
                <button type="button" class="pill-btn" onclick="openMediaDeckInFocus('${escapeHtmlSafe(d.subdeck)}')">Modo Foco</button>
                <button type="button" class="pill-btn" onclick="openMediaDeckInPodcast('${escapeHtmlSafe(d.subdeck)}')" style="color: var(--purple);">Podcast</button>
                <button type="button" class="pill-btn" onclick="selectMediaDeckBySlug('${safeSlug}')">Detalhes</button>
              </div>
              <button type="button" class="pill-btn" onclick="deleteMediaDeckBySlug('${safeSlug}')" style="color: var(--color-unknown);">Excluir</button>
            </div>
            <div class="spoiler-shield-box tnum">
              <div class="spoiler-shield-row">
                <span style="font-size: 11.5px; color: var(--muted);">Estou no cap.</span>
                <input type="number" id="media-chap-${safeSlug}" class="select-custom spoiler-chap-input" min="1" max="${totalChaps}" value="${curChap}" aria-label="Capítulo atual">
                <span style="font-size: 11.5px; color: var(--muted);">/ ${totalChaps}</span>
                <button type="button" class="pill-btn" onclick="updateMediaChapterProgress('${safeSlug}')">Salvar cap.</button>
                ${idxHint}
              </div>
              <div class="spoiler-shield-row">
                <input type="text" id="media-cap-word-${safeSlug}" class="input-search" style="flex: 1; min-width: 150px; height: 32px; font-size: 12px;" placeholder="Palavra que não soube lendo até o cap. ${curChap}..." onkeydown="if(event.key==='Enter'){event.preventDefault();captureWordFromMedia('${safeSlug}');}">
                <button type="button" class="dictation-btn primary" style="padding: 5px 11px; font-size: 11.5px;" onclick="captureWordFromMedia('${safeSlug}')">Capturar i+1</button>
              </div>
              <div id="media-cap-res-${safeSlug}" class="spoiler-capture-result" hidden></div>
            </div>
          </div>`;
        }).join("");

        // Atualiza card de Obras dentro da aba Progresso (Analytics)
        const anaObras = document.getElementById("ana-media-obras");
        if (anaObras) {
          if (!mediaDecksCache.length) {
            anaObras.innerHTML = `<div style="font-size: 12px; color: var(--muted);">Nenhuma obra minerada ainda. Adicione um livro ou legenda na aba <strong>Mídia</strong>.</div>`;
          } else {
            anaObras.innerHTML = mediaDecksCache.slice(0, 6).map((d) => {
              const liveCov = d.live ? d.live.live_coverage_pct : (d.stats ? d.stats.current_coverage_pct : 0);
              return `<div class="ana-band-row" onclick="openMediaDeckInFocus('${escapeHtmlSafe(d.subdeck)}')">
                <div style="display: flex; justify-content: space-between; align-items: center; font-size: 12px; margin-bottom: 5px; gap: 8px;">
                  <strong style="color: var(--text);">${escapeHtmlSafe(d.title)} <span style="color: var(--muted); font-weight: 400; font-size: 11px;">· ${escapeHtmlSafe(d.chapter_label)}</span></strong>
                  <span class="tnum" style="font-family: var(--font-mono); font-size: 11px; color: var(--color-known); font-weight: 700;">${liveCov}% cob.</span>
                </div>
                <div class="ana-track"><span style="width: ${Math.min(100, liveCov)}%; background: var(--color-known);"></span></div>
              </div>`;
            }).join("");
          }
        }
      } catch (_) {}
    }

    async function updateMediaChapterProgress(slug) {
      const inp = document.getElementById("media-chap-" + slug);
      if (!inp) return;
      const chap = Math.max(1, parseInt(inp.value, 10) || 1);
      try {
        const res = await fetch("/api/media-progress", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ slug, current_chapter: chap }),
        });
        const data = await res.json();
        if (!res.ok || !data.success) throw new Error(data.error || "Erro ao salvar capítulo.");
        inp.value = data.current_chapter;
        const wordInp = document.getElementById("media-cap-word-" + slug);
        if (wordInp) wordInp.placeholder = `Palavra que não soube lendo até o cap. ${data.current_chapter}...`;
        showToast(`Progresso salvo: Cap. ${data.current_chapter} / ${data.total_chapters} (anti-spoiler ativo).`);
      } catch (err) {
        showToast(err && err.message ? err.message : "Não foi possível salvar o capítulo.", false);
      }
    }

    async function captureWordFromMedia(slug) {
      const wordInp = document.getElementById("media-cap-word-" + slug);
      const chapInp = document.getElementById("media-chap-" + slug);
      const resBox = document.getElementById("media-cap-res-" + slug);
      const word = (wordInp ? wordInp.value : "").trim();
      if (!word) return showToast("Digite a palavra encontrada na leitura.", false);
      const chap = Math.max(1, parseInt(chapInp ? chapInp.value : "1", 10) || 1);
      try {
        const res = await fetch("/api/media-capture-word", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ slug, word, current_chapter: chap, save_to_vocab: true }),
        });
        const data = await res.json();
        if (!res.ok || !data.success) throw new Error(data.error || "Falha ao capturar palavra.");
        if (wordInp) wordInp.value = "";
        const badge = data.source === "media"
          ? `Cap. ${data.chapter_idx} (${data.is_strict_i1 ? "i+1 limpa" : "obra sem spoiler"})`
          : `Fallback neutro sem spoiler (não encontrada até o cap. ${data.max_chapter})`;
        if (resBox) {
          resBox.hidden = false;
          resBox.innerHTML = `
            <div style="display:flex; justify-content:space-between; gap:8px; flex-wrap:wrap; margin-bottom:4px;">
              <strong>“${escapeHtmlSafe(data.word)}” salva como Gap</strong>
              <span style="color: var(--cyan); font-size: 11px;">${escapeHtmlSafe(badge)}</span>
            </div>
            ${data.sentence ? `<div style="font-size: 12.5px; color: var(--text);">“${escapeHtmlSafe(data.sentence)}”</div>` : `<div style="font-size: 12px; color: var(--muted);">Salva sem frase ainda (use Curadoria no Anki Hub).</div>`}
            ${data.definition_en ? `<div style="font-size: 11.5px; color: var(--muted); margin-top: 3px;">${escapeHtmlSafe(data.definition_en)}</div>` : ""}
          `;
        }
        showToast(`“${data.word}” adicionada aos Gaps (${badge}).`);
        fetchStatus();
      } catch (err) {
        showToast(err && err.message ? err.message : "Erro ao capturar palavra.", false);
      }
    }

    function selectMediaDeckBySlug(slug) {
      const found = mediaDecksCache.find(d => d.slug === slug);
      if (found) {
        activeMediaDeck = found;
        renderMediaDeckDetail(found);
        loadMediaDecksList(true);
      }
    }

    function renderMediaCoverageCurveSvg(curve) {
      if (!curve || curve.length < 2) return "";
      const w = 620, h = 150, padL = 40, padR = 16, padT = 16, padB = 26;
      const plotW = w - padL - padR, plotH = h - padT - padB;
      const maxW = Math.max(1, curve[curve.length - 1].words_learned || 1);
      const xFor = (n) => padL + (n / maxW) * plotW;
      const yFor = (p) => padT + plotH - (Math.min(100, Math.max(0, p)) / 100) * plotH;
      const y95 = yFor(95);
      const pts = curve.map(c => `${xFor(c.words_learned).toFixed(1)},${yFor(c.coverage_pct).toFixed(1)}`).join(" ");
      const area = `${padL},${(padT + plotH).toFixed(1)} ${pts} ${xFor(maxW).toFixed(1)},${(padT + plotH).toFixed(1)}`;
      const dots = curve.map(c => `<circle cx="${xFor(c.words_learned).toFixed(1)}" cy="${yFor(c.coverage_pct).toFixed(1)}" r="3.5" fill="var(--color-known)"><title>+${c.words_learned} palavras -> ${c.coverage_pct}% de cobertura</title></circle>`).join("");
      return `<div class="ana-svg-stage" style="padding: 10px 12px; border: 1px solid var(--line); border-radius: 10px; background: var(--surface);">
        <div style="width: 100%; display: flex; justify-content: space-between; font-size: 11px; color: var(--muted);">
          <span>Curva de Cobertura Lexical da Obra (Meta 95% de leitura fluida)</span>
          <span>Eixo X: palavras-chave estudadas · Eixo Y: compreensão do texto</span>
        </div>
        <svg viewBox="0 0 ${w} ${h}" style="max-height: 155px;">
          <line x1="${padL}" y1="${y95.toFixed(1)}" x2="${w - padR}" y2="${y95.toFixed(1)}" stroke="var(--color-known)" stroke-width="1.2" stroke-dasharray="4 3"/>
          <text x="${w - padR}" y="${(y95 - 4).toFixed(1)}" text-anchor="end" fill="var(--color-known)" font-size="9.5" font-weight="700">95% Zona Fluida</text>
          <text x="${padL - 6}" y="${yFor(100).toFixed(1)}" text-anchor="end" dominant-baseline="middle" fill="var(--dim)" font-size="9.5">100%</text>
          <text x="${padL - 6}" y="${yFor(50).toFixed(1)}" text-anchor="end" dominant-baseline="middle" fill="var(--dim)" font-size="9.5">50%</text>
          <polygon points="${area}" fill="color-mix(in oklab, var(--cyan) 16%, transparent)"/>
          <polyline points="${pts}" fill="none" stroke="var(--cyan)" stroke-width="2.2"/>
          ${dots}
        </svg>
      </div>`;
    }

    function switchMediaPreviewTab(tab) {
      activeMediaPreviewTab = tab === "expressions" ? "expressions" : "words";
      document.getElementById("btn-media-tab-words")?.classList.toggle("active", activeMediaPreviewTab === "words");
      document.getElementById("btn-media-tab-expr")?.classList.toggle("active", activeMediaPreviewTab === "expressions");
      if (activeMediaDeck) renderMediaPreviewList(activeMediaDeck);
    }

    function renderMediaPreviewList(deck) {
      const box = document.getElementById("media-preview-list");
      if (!box) return;
      const items = activeMediaPreviewTab === "expressions" ? (deck.top_expressions || []) : (deck.top_words || []);
      if (!items.length) {
        box.innerHTML = `<div style="font-size: 12px; color: var(--muted); padding: 12px;">Nenhum item nesta categoria para esta obra.</div>`;
        return;
      }
      box.innerHTML = items.slice(0, 25).map((it) => `
        <div class="media-term-row">
          <div style="display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap;">
            <div>
              <strong style="font-size: 14px; color: var(--text);">${escapeHtmlSafe(it.word)}</strong>
              <span class="pos-badge" style="margin-left: 6px;">${escapeHtmlSafe(it.kind || it.pos || 'term')}</span>
              ${it.ipa ? `<span class="ipa-badge" style="margin-left: 6px; font-size: 12px;">/${escapeHtmlSafe(it.ipa)}/</span>` : ""}
            </div>
            <span class="cefr-badge tnum">${it.freq}x na obra</span>
          </div>
          ${it.definition_en ? `<div style="font-size: 12px; color: var(--muted);">${escapeHtmlSafe(it.definition_en)}</div>` : ""}
          ${it.quote ? `<div style="font-size: 12.5px; color: var(--text); border-left: 2px solid var(--cyan); padding-left: 8px; margin-top: 2px;">"${escapeHtmlSafe(it.quote)}"</div>` : ""}
        </div>
      `).join("");
    }

    function closeMediaDeckDetail() {
      activeMediaDeck = null;
      const sec = document.getElementById("media-result-section");
      if (sec) sec.style.display = "none";
      loadMediaDecksList(true);
    }

    function renderMediaDeckDetail(deck) {
      const sec = document.getElementById("media-result-section");
      if (!sec || !deck) return;
      if (typeof switchLibraryTab === "function" && activeLibraryTab !== "catalog") {
        switchLibraryTab("catalog", false);
      }
      sec.style.display = "block";
      requestAnimationFrame(() => {
        try { sec.scrollIntoView({ behavior: "smooth", block: "start" }); } catch (_) {}
      });
      const st = deck.stats || {};
      const liveCov = (deck.live && deck.live.live_coverage_pct != null) ? deck.live.live_coverage_pct : (st.current_coverage_pct || 0);
      document.getElementById("media-res-badge").textContent = (deck.media_type || "MIDIA").toUpperCase();
      document.getElementById("media-res-title").textContent = deck.title || "Obra";
      document.getElementById("media-res-subtitle").textContent = `${deck.chapter_label || "Texto Completo"} · Criado em ${(deck.created_at || "").replace("T", " ")}`;
      document.getElementById("media-kpi-cov").textContent = `${liveCov}%`;
      document.getElementById("media-kpi-tokens").textContent = `${(st.total_tokens || 0).toLocaleString("pt-BR")} palavras analisadas`;
      document.getElementById("media-kpi-95").textContent = st.words_to_95_pct || 0;
      document.getElementById("media-kpi-proj").textContent = `${st.projected_coverage_pct || liveCov}%`;
      document.getElementById("media-kpi-decksize").textContent = `${st.deck_size || 0} termos prontos no deck`;
      document.getElementById("media-kpi-expr").textContent = st.expressions_found || 0;
      const curveBox = document.getElementById("media-coverage-curve-box");
      if (curveBox) curveBox.innerHTML = renderMediaCoverageCurveSvg(deck.coverage_curve || []);
    }

    function openMediaDeckInFocus(subdeckId) {
      if (!subdeckId) return;
      const sel = document.getElementById("select-subdeck");
      if (sel) {
        if (!Array.from(sel.options).some(o => o.value === subdeckId)) {
          const grp = document.getElementById("optgroup-media-decks") || sel;
          const opt = document.createElement("option");
          opt.value = subdeckId;
          opt.textContent = subdeckId.replace("media:", "Mídia · ");
          grp.appendChild(opt);
        }
        sel.value = subdeckId;
      }
      switchModule("vocab");
      switchView("focus");
      onSubdeckChange();
    }

    function openActiveMediaInFocus() {
      if (activeMediaDeck) openMediaDeckInFocus(activeMediaDeck.subdeck);
    }

    function openMediaDeckInPodcast(subdeckId) {
      if (!subdeckId) return;
      const sel = document.getElementById("select-subdeck");
      if (sel) {
        if (!Array.from(sel.options).some(o => o.value === subdeckId)) {
          const grp = document.getElementById("optgroup-media-decks") || sel;
          const opt = document.createElement("option");
          opt.value = subdeckId;
          opt.textContent = subdeckId.replace("media:", "Mídia · ");
          grp.appendChild(opt);
        }
        sel.value = subdeckId;
      }
      switchModule("listening");
      switchListeningSubmode("podcast");
      const srcEl = document.getElementById("podcast-source-select");
      if (srcEl) srcEl.value = "subdeck";
      loadImmersionPlaylist(true);
    }

    function openActiveMediaInPodcast() {
      if (activeMediaDeck) openMediaDeckInPodcast(activeMediaDeck.subdeck);
    }

    async function deleteMediaDeckBySlug(slug) {
      try {
        const res = await fetch("/api/media-delete", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ slug })
        });
        const data = await res.json();
        if (data.success) {
          if (activeMediaDeck && activeMediaDeck.slug === slug) {
            activeMediaDeck = null;
            const sec = document.getElementById("media-result-section");
            if (sec) sec.style.display = "none";
          }
          showToast("Deck de mídia removido.");
          loadMediaDecksList(true);
        }
      } catch (_) {}
    }

    // Popula decks de mídia salvos no seletor de Vocabulário logo ao iniciar
    setTimeout(() => { loadMediaDecksList(true); }, 350);

    // Listening uses real local media; no synthesized placeholder sound.
    const LISTENING_STORAGE = 'lexis_listening_v2';
    function readListeningStore(key, fallback) {
      try { return JSON.parse(localStorage.getItem(key)) || fallback; } catch (_) { return fallback; }
    }
    function writeListeningStore(key, value) {
      try { localStorage.setItem(key, JSON.stringify(value)); return true; }
      catch (_) { showToast('Não foi possível salvar neste navegador. Mantenha esta aba aberta.', false); return false; }
    }
    const listeningSessions = readListeningStore(LISTENING_STORAGE, {});
    const pendingListening = readListeningStore(LISTENING_STORAGE + '_pending', {});
    const sentListening = readListeningStore(LISTENING_STORAGE + '_sent', {});
    const listeningSends = new Map();
    let audioTracks = [], audioTrackIndex = 0, audioObjectURL = null, localObjectURL = null;
    let listeningRate = 1, currentDictationSpeed = 1;
    let currentSegmentIndex = 0, ytPlayer = null, ytReady = false, ytLoading = false;
    let youtubeLoadTimeout = null;
    let videoTimeCheckInterval = null, segmentUnlocked = false, segmentAssisted = false;
    let selectedListeningSubmode = 'video', localVideoData = null, selectedYoutubeData = null;
    let localMediaIdentity = '', currentSourceKey = '', sessionCompleted = false;
    const VIDEO_PRESETS = {
      jobs: { sessionId: 'preset:jobs', legacySessionKey: 'f3ccabbf', videoId: 'UF8uR6Z6KLc', title: 'Steve Jobs · Discurso Stanford', segments: [
        { start: 25.8, end: 30.1, en: 'I am honored to be with you today for your commencement.', pt: 'Sinto-me honrado por estar com vocês hoje na sua formatura.' },
        { start: 30.1, end: 35.2, en: 'from one of the finest universities in the world.', pt: 'em uma das melhores universidades do mundo.' },
        { start: 37.3, end: 41.2, en: 'I never graduated from college.', pt: 'Eu nunca me formei na faculdade.' }
      ] }
    };
    let activeVideoData = structuredClone(VIDEO_PRESETS.jobs);
    selectedYoutubeData = activeVideoData;
    function listeningHash(text) {
      let hash = 2166136261;
      for (const char of text) hash = Math.imul(hash ^ char.charCodeAt(0), 16777619);
      return (hash >>> 0).toString(16);
    }
    function mediaIdentity(file) { return [file.name, file.size, file.lastModified].join(':'); }
    function sourceKey(data) {
      if (data.sessionId) return data.sessionId;
      return listeningHash(JSON.stringify([data.videoId || data.identity || data.title, data.segments]));
    }
    function currentSegment() { return activeVideoData.segments[currentSegmentIndex]; }
    const dictationTimingOverrides = readListeningStore(LISTENING_STORAGE + '_timings', {});
    function currentSegmentTiming() {
      const segment = currentSegment();
      if (!segment) return null;
      const override = (dictationTimingOverrides[currentSourceKey] || {})[currentSegmentIndex];
      return override && Number.isFinite(override.start) && Number.isFinite(override.end) && override.start >= 0 && override.end > override.start ? override : { start: segment.start, end: segment.end };
    }
    function updateDictationTimingLabels() {
      const timing = currentSegmentTiming();
      const start = document.getElementById('dictation-start-time');
      const end = document.getElementById('dictation-end-time');
      start.disabled = end.disabled = !timing;
      if (!timing) { start.value = ''; end.value = ''; return; }
      start.value = timing.start.toFixed(2);
      end.value = timing.end.toFixed(2);
      document.getElementById('dictation-time-label').textContent = 'Trecho: ' + formatTime(timing.start) + ' – ' + formatTime(timing.end);
    }
    function saveDictationTiming(start, end) {
      if (!currentSegment() || !Number.isFinite(start) || !Number.isFinite(end) || start < 0 || end <= start) {
        showToast('Informe um início válido e um fim maior que o início.', false); return false;
      }
      const duration = VideoController.isLocal ? document.getElementById('local-video-player').duration : ytReady && ytPlayer.getDuration ? ytPlayer.getDuration() : NaN;
      if (Number.isFinite(duration) && duration > 0 && end > duration) {
        showToast('O fim do trecho ultrapassa a duração do vídeo.', false); return false;
      }
      dictationTimingOverrides[currentSourceKey] = dictationTimingOverrides[currentSourceKey] || {};
      dictationTimingOverrides[currentSourceKey][currentSegmentIndex] = { start, end };
      writeListeningStore(LISTENING_STORAGE + '_timings', dictationTimingOverrides);
      updateDictationTimingLabels();
      return true;
    }
    function applyDictationTiming() {
      const startText = document.getElementById('dictation-start-time').value;
      const endText = document.getElementById('dictation-end-time').value;
      if (!startText || !endText) return showToast('Preencha os dois tempos em segundos.', false);
      if (saveDictationTiming(Number(startText), Number(endText))) {
        stopVideoWatcher(); VideoController.pause();
        showToast('Limites ajustados. Sua resposta foi mantida; repita o trecho para conferir.');
      }
    }
    function resetDictationTiming() {
      if (!currentSegment()) return;
      if (dictationTimingOverrides[currentSourceKey]) delete dictationTimingOverrides[currentSourceKey][currentSegmentIndex];
      writeListeningStore(LISTENING_STORAGE + '_timings', dictationTimingOverrides);
      stopVideoWatcher(); VideoController.pause(); updateDictationTimingLabels();
    }
    function extendDictationSegment() {
      const timing = currentSegmentTiming();
      if (!timing) return;
      const duration = VideoController.isLocal ? document.getElementById('local-video-player').duration : ytReady && ytPlayer.getDuration ? ytPlayer.getDuration() : NaN;
      const end = Number.isFinite(duration) && duration > 0 ? Math.min(duration, timing.end + 2) : timing.end + 2;
      if (end <= timing.end) return showToast('Este trecho já chega ao fim do vídeo.', false);
      if (!saveDictationTiming(timing.start, end)) return;
      // Continue from the prior boundary, with a small overlap, without resetting the answer.
      VideoController.seekTo(Math.max(timing.start, timing.end - .3), true);
      startVideoWatcher(); focusDictationInput();
    }
    function isListeningVisible() { return document.getElementById('view-module-listening').classList.contains('active'); }
    function pauseListeningMedia() {
      stopVideoWatcher();
      const local = document.getElementById('local-video-player');
      if (local) local.pause();
      if (ytReady && ytPlayer && ytPlayer.pauseVideo) ytPlayer.pauseVideo();
      stopListeningAudio();
      stopPodcastPlayback();
      if (currentSourceKey) persistDictationSession();
    }
    const VideoController = {
      isLocal: false,
      play() {
        if (!isListeningVisible() || selectedListeningSubmode !== 'video') return;
        if (this.isLocal) {
          const video = document.getElementById('local-video-player');
          if (!video.src) return showToast('Escolha primeiro o vídeo local.', false);
          video.playbackRate = currentDictationSpeed;
          video.play().catch(() => { stopVideoWatcher(); showToast('Não foi possível reproduzir. Verifique o formato do arquivo.', false); });
        } else if (ytReady) {
          ytPlayer.setPlaybackRate(currentDictationSpeed);
          ytPlayer.playVideo();
        } else showToast('O player ainda está carregando. Tente novamente em instantes.', false);
      },
      pause() {
        if (this.isLocal) document.getElementById('local-video-player').pause();
        else if (ytReady) ytPlayer.pauseVideo();
      },
      seekTo(seconds, andPlay = false) {
        if (this.isLocal) {
          const video = document.getElementById('local-video-player');
          if (!video.src || video.readyState < 1) return;
          video.currentTime = Math.max(0, Math.min(seconds, Number.isFinite(video.duration) ? video.duration : seconds));
        } else if (ytReady) ytPlayer.seekTo(Math.max(0, seconds), true);
        if (!andPlay) this.pause();
        if (andPlay) this.play();
      },
      getCurrentTime() {
        return this.isLocal ? document.getElementById('local-video-player').currentTime : (ytReady ? ytPlayer.getCurrentTime() : 0);
      },
      setSpeed(speed) {
        currentDictationSpeed = speed;
        if (this.isLocal) document.getElementById('local-video-player').playbackRate = speed;
        else if (ytReady) ytPlayer.setPlaybackRate(speed);
        document.getElementById('dictation-speed-toggle').textContent = speed + '×';
      }
    };
    function toggleDictationSpeed() {
      let speeds = [1, .75, .5];
      if (!VideoController.isLocal && ytReady && ytPlayer.getAvailablePlaybackRates) {
        const available = ytPlayer.getAvailablePlaybackRates();
        speeds = speeds.filter(speed => available.includes(speed));
      }
      if (!speeds.length) speeds = [1];
      VideoController.setSpeed(speeds[(speeds.indexOf(currentDictationSpeed) + 1) % speeds.length]);
    }
    let videoExerciseMode = 'recognition';
    let listeningQueueItems = [];
    let listeningQueueFilter = 'active';
    let activeQueueItemId = null;

    function switchVideoExerciseMode(mode, persist = true) {
      if (!['recognition', 'dictation'].includes(mode)) return;
      videoExerciseMode = mode;
      if (persist) {
        try { localStorage.setItem('lexis_video_exercise_mode', mode); } catch (_) {}
      }
      const recEl = document.getElementById('listening-recognition-mode');
      const dicEl = document.getElementById('listening-dictation-mode');
      if (recEl) recEl.hidden = mode !== 'recognition';
      if (dicEl) dicEl.hidden = mode !== 'dictation';
      const btnRec = document.getElementById('btn-ex-recognition');
      const btnDic = document.getElementById('btn-ex-dictation');
      if (btnRec) {
        btnRec.classList.toggle('primary', mode === 'recognition');
        btnRec.setAttribute('aria-pressed', String(mode === 'recognition'));
      }
      if (btnDic) {
        btnDic.classList.toggle('primary', mode === 'dictation');
        btnDic.setAttribute('aria-pressed', String(mode === 'dictation'));
      }
      if (mode === 'dictation') focusDictationInput();
    }

    function switchListeningSubmode(submode) {
      if (submode === 'books') { switchModule('library'); return; }
      if (!['video', 'audio', 'queue', 'podcast'].includes(submode)) return;
      pauseListeningMedia();
      selectedListeningSubmode = submode;
      if (submode !== 'podcast') {
        lastListeningMode = submode;
        try { localStorage.setItem('lexis_listening_mode', submode); } catch (_) {}
      }
      if (isListeningVisible()) syncStudyNavigation(submode === 'podcast' ? 'immersion' : 'listening');
      document.querySelector('#view-module-listening .listening-title-row .mode-pill-toggle').hidden = submode === 'podcast';
      document.querySelector('#view-module-listening .listening-pill').textContent = submode === 'podcast' ? 'ESTUDAR · IMERSÃO' : 'ESTUDAR · LISTENING';
      document.getElementById('submode-video-container').style.display = submode === 'video' ? 'block' : 'none';
      const videoNotices = document.querySelectorAll('.video-dictation-notice');
      videoNotices.forEach(el => { el.style.display = submode === 'video' ? '' : 'none'; });
      document.getElementById('submode-audio-container').style.display = submode === 'audio' ? 'grid' : 'none';
      const queueContainer = document.getElementById('submode-queue-container');
      if (queueContainer) queueContainer.style.display = submode === 'queue' ? 'flex' : 'none';
      const podContainer = document.getElementById('submode-podcast-container');
      if (podContainer) podContainer.style.display = submode === 'podcast' ? 'grid' : 'none';
      for (const mode of ['books', 'video', 'audio', 'queue', 'podcast']) {
        const btn = document.getElementById('btn-mode-' + mode);
        if (!btn) continue;
        btn.classList.toggle('active', mode === submode);
        btn.setAttribute('aria-pressed', String(mode === submode));
      }
      const titles = {
        books: 'Livros, Séries e Textos (Meta 95%)',
        video: 'Reconhecimento Auditivo',
        audio: 'Escuta às Cegas',
        queue: 'Fila de Treino Auditivo',
        podcast: 'Playlist Contínua de Imersão'
      };
      const crumbs = {
        books: '/ Livros e Textos',
        video: '/ Vídeo',
        audio: '/ Escuta às Cegas',
        queue: '/ Fila de Treino',
        podcast: '/ Imersão Contínua'
      };
      const descs = {
        books: 'Envie um livro (.epub), legenda (.srt/.vtt) ou cole um capítulo. O Lexis cruza com seu mapa e gera o deck para leitura fluida.',
        video: 'Ouça o trecho sem legenda e marque se entendeu na fala natural. O que não reconhecer vai para sua fila própria de repetição auditiva.',
        audio: 'Escolha um áudio real, ouça sem legenda e salve na Fila de Treino apenas os trechos difíceis.',
        queue: 'Trechos salvos para repetição auditiva, separados do Vocabulário. Só saem da fila quando você marcar como Dominado.',
        podcast: 'Podcast pessoal contínuo com repetição reflexiva (1x -> Pausa -> 2x) e controle na tela de bloqueio.'
      };
      document.querySelector('.listening-title-row h2').textContent = titles[submode];
      if (isListeningVisible()) document.getElementById('breadcrumb-subview').textContent = crumbs[submode];
      document.getElementById('listening-submode-desc').textContent = descs[submode];
      if (submode === 'books') {
        loadMediaDecksList();
      } else if (submode === 'queue') {
        loadListeningQueue();
      } else if (submode === 'podcast' && !podcastTracks.length) {
        loadImmersionPlaylist();
      }
    }
    function switchVideoSource(source) {
      if (!['local', 'youtube'].includes(source)) return;
      pauseListeningMedia();
      const local = source === 'local';
      VideoController.isLocal = local;
      document.getElementById('btn-src-yt').classList.toggle('active', !local);
      document.getElementById('btn-src-local').classList.toggle('active', local);
      document.getElementById('yt-controls-wrap').style.display = local ? 'none' : 'flex';
      document.getElementById('local-controls-wrap').style.display = local ? 'flex' : 'none';
      document.getElementById('yt-player-frame').style.display = local ? 'none' : 'block';
      document.getElementById('local-video-player').style.display = local ? 'block' : 'none';
      document.getElementById('listening-player-status').textContent = '';
      activeVideoData = local ? (localVideoData || { title: 'Vídeo local', segments: [] }) : selectedYoutubeData;
      activateDictationData();
      if (!local) initYouTubePlayer();
    }
    async function onLocalVideoSelected(event) {
      const file = event.target.files && event.target.files[0];
      if (!file) return;
      pauseListeningMedia();
      const video = document.getElementById('local-video-player');
      document.getElementById('local-file-status').textContent = 'Salvando vídeo na Biblioteca...';
      let savedUrl = '';
      let savedId = mediaIdentity(file);
      try {
        const res = await fetch('/api/library/media/upload', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/octet-stream',
            'X-Filename': encodeURIComponent(file.name),
            'X-Title': encodeURIComponent(file.name.replace(/\.[^.]+$/, '')),
            'X-Kind': 'video',
          },
          body: file,
        });
        const up = await res.json();
        if (res.ok && up.success && up.item) {
          savedUrl = up.item.url;
          savedId = up.item.id;
          activeSavedLocalVideoId = up.item.id;
          savedLibraryAudios = Array.isArray(up.items) ? up.items : savedLibraryAudios;
          renderLibraryAudios();
        }
      } catch (_) {}
      if (!savedUrl) {
        if (localObjectURL) URL.revokeObjectURL(localObjectURL);
        localObjectURL = URL.createObjectURL(file);
        savedUrl = localObjectURL;
      }
      localMediaIdentity = savedId;
      localVideoData = { title: file.name, identity: savedId, url: savedUrl, isLocal: true, segments: [] };
      activeVideoData = localVideoData;
      video.src = savedUrl;
      video.onplay = startVideoWatcher;
      video.onpause = stopVideoWatcher;
      video.onended = stopVideoWatcher;
      video.onerror = () => showToast('Não foi possível abrir o vídeo. Tente MP4 (H.264) ou WebM.', false);
      video.onloadedmetadata = () => {
        if (VideoController.isLocal && currentSegmentTiming()) VideoController.seekTo(currentSegmentTiming().start);
      };
      video.load();
      activateDictationData();
      document.getElementById('local-file-status').textContent = 'Vídeo salvo na Biblioteca: ' + file.name + ' · Anexe a legenda (.srt/.vtt) se desejar.';
    }
    function parseTimeStr(text) {
      const parts = String(text || '').trim().replace(',', '.').split(':').map(Number);
      if (!parts.length || parts.length > 3 || parts.some(n => !Number.isFinite(n) || n < 0)) return NaN;
      return parts.reduce((seconds, part) => seconds * 60 + part, 0);
    }
    function parseSRTorVTT(text) {
      const blocks = String(text || '').replace(/^\uFEFF/, '').replace(/\r\n?/g, '\n').split(/\n\s*\n/);
      const segments = [];
      const timestamp = /((?:\d{1,}:)?\d{2}:\d{2}[,.]\d{3})\s*-->\s*((?:\d{1,}:)?\d{2}:\d{2}[,.]\d{3})/;
      for (const block of blocks) {
        const lines = block.trim().split('\n');
        if (/^(NOTE|STYLE|REGION)(\s|$)/.test(lines[0])) continue;
        const i = lines.findIndex(line => timestamp.test(line));
        if (i < 0) continue;
        const match = lines[i].match(timestamp);
        const start = parseTimeStr(match[1]), end = parseTimeStr(match[2]);
        const en = lines.slice(i + 1).join(' ').replace(/<[^>]*>/g, '').replace(/\{\\[^}]*\}/g, '').replace(/&amp;/g, '&').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&nbsp;/g, ' ').trim();
        if (Number.isFinite(start) && Number.isFinite(end) && start >= 0 && end > start && en) segments.push({ start, end, en, pt: '' });
      }
      return segments.sort((a, b) => a.start - b.start);
    }
    async function importListeningCaptions(event, source) {
      const file = event.target.files && event.target.files[0];
      if (!file) return;
      const data = source === 'local' ? localVideoData : selectedYoutubeData;
      const audioAtStart = audioObjectURL;
      if (source !== 'audio' && !data) return showToast('Escolha primeiro o vídeo.', false);
      if (source === 'audio' && !audioObjectURL) return showToast('Escolha primeiro o áudio.', false);
      try {
        let segments = parseSRTorVTT(await file.text());
        const media = source === 'audio' ? listeningAudio() : source === 'local' ? document.getElementById('local-video-player') : null;
        if (media && Number.isFinite(media.duration)) segments = segments.filter(seg => seg.end <= media.duration + .1);
        if (!segments.length) throw Error('A legenda não contém trechos válidos.');
        if (source === 'audio') {
          if (audioAtStart !== audioObjectURL) return;
          audioTracks = segments;
          audioTrackIndex = 0;
          stopListeningAudio();
          selectListeningTrack(0);
          if (activeSavedAudioId) {
            fetch('/api/library/audios/segments', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ id: activeSavedAudioId, segments }),
            }).then(r => r.json()).then(d => {
              if (d && d.items) { savedLibraryAudios = d.items; renderLibraryAudios(); }
            }).catch(() => {});
          }
        } else {
          if (data !== (source === 'local' ? localVideoData : selectedYoutubeData)) return;
          data.segments = segments;
          delete data.sessionId; delete data.legacySessionKey;
          if (VideoController.isLocal === (source === 'local')) {
            pauseListeningMedia();
            activeVideoData = data;
            activateDictationData();
          }
          if (source === 'youtube' && data && data.videoId) {
            fetch('/api/library/videos/save', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ videoId: data.videoId, title: data.title || '', segments }),
            }).then(r => r.json()).then(d => {
              if (d && d.items) { savedLibraryVideos = d.items; renderLibraryVideos(); }
            }).catch(() => {});
          } else if (source === 'local' && activeSavedLocalVideoId) {
            fetch('/api/library/audios/segments', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ id: activeSavedLocalVideoId, segments }),
            }).then(r => r.json()).then(d => {
              if (d && d.items) { savedLibraryAudios = d.items; renderLibraryAudios(); }
            }).catch(() => {});
          }
        }
        showToast(segments.length + ' trechos importados. Confira a sincronização com seu arquivo.');
      } catch (error) { showToast(error.message || 'Não foi possível ler a legenda.', false); }
    }
    function onLocalSrtSelected(event) { return importListeningCaptions(event, 'local'); }
    function onYoutubeSrtSelected(event) { return importListeningCaptions(event, 'youtube'); }
    function onListeningCaptionsSelected(event) { return importListeningCaptions(event, 'audio'); }
    function initYouTubePlayer() {
      if (ytPlayer || ytLoading || VideoController.isLocal) return;
      if (window.YT && window.YT.Player) return setupYTInstance();
      ytLoading = true;
      document.getElementById('listening-player-status').textContent = 'Carregando player do YouTube…';
      clearTimeout(youtubeLoadTimeout);
      youtubeLoadTimeout = setTimeout(() => {
        if (!ytReady && !VideoController.isLocal) document.getElementById('listening-player-status').textContent = 'O YouTube está demorando para responder. Verifique a conexão ou use um vídeo local.';
      }, 12000);
      const tag = document.createElement('script');
      tag.src = 'https://www.youtube.com/iframe_api';
      tag.id = 'lexis-youtube-api';
      tag.onerror = () => { ytLoading = false; clearTimeout(youtubeLoadTimeout); tag.remove(); document.getElementById('listening-player-status').textContent = 'YouTube indisponível. Use um vídeo local ou entre novamente no módulo para tentar outra vez.'; };
      window.onYouTubeIframeAPIReady = () => { ytLoading = false; if (!VideoController.isLocal) setupYTInstance(); };
      document.head.appendChild(tag);
    }
    function setupYTInstance() {
      if (ytPlayer) return;
      ytPlayer = new YT.Player('yt-player-frame', {
        height: '100%', width: '100%', videoId: selectedYoutubeData.videoId,
        playerVars: { autoplay: 0, controls: 1, rel: 0, cc_load_policy: 0, playsinline: 1, origin: location.origin },
        events: { onReady: onPlayerReady, onStateChange: onPlayerStateChange,
          onPlaybackRateChange: event => { currentDictationSpeed = event.data; document.getElementById('dictation-speed-toggle').textContent = event.data + '×'; },
          onError: () => { stopVideoWatcher(); document.getElementById('listening-player-status').textContent = 'O YouTube não conseguiu abrir este vídeo. Verifique o link e a permissão de reprodução ou escolha outro vídeo.'; } }
      });
    }
    async function fetchYoutubeTranscript(videoId) {
      if (!videoId) return false;
      const targetData = selectedYoutubeData;
      const requestToken = Symbol('transcript');
      if (!targetData) return false;
      targetData.transcriptRequest = requestToken;
      const isCurrent = () => selectedYoutubeData === targetData && targetData.transcriptRequest === requestToken && !VideoController.isLocal;
      const statusEl = document.getElementById('listening-player-status');
      if (statusEl) statusEl.textContent = 'Carregando frases completas do YouTube...';
      try {
        const resp = await fetch('/api/youtube-transcript?v=' + encodeURIComponent(videoId));
        const data = await resp.json();
        if (!isCurrent()) return false;
        if (data && data.success && data.segments && data.segments.length > 0) {
          targetData.segments = data.segments;
          if (statusEl) statusEl.textContent = '';
          activateDictationData();
          showToast(`Sucesso! ${data.total} frases carregadas do vídeo.`);
          return true;
        } else if (statusEl) {
          statusEl.textContent = data.error || '';
        }
      } catch (err) {
        if (isCurrent() && statusEl) statusEl.textContent = 'Não foi possível carregar a transcrição. Tente novamente ou importe uma legenda.';
      }
      return false;
    }

    function prevDictationSegment() {
      if (!activeVideoData || !activeVideoData.segments || activeVideoData.segments.length === 0) return;
      if (currentSegmentIndex > 0) {
        loadSegment(currentSegmentIndex - 1);
      } else {
        showToast('Você já está na primeira frase.');
      }
    }

    function skipToNextSegment() {
      if (!activeVideoData || !activeVideoData.segments || activeVideoData.segments.length === 0) return;
      if (currentSegmentIndex < activeVideoData.segments.length - 1) {
        loadSegment(currentSegmentIndex + 1);
      } else {
        showToast('Você está na última frase do vídeo.');
      }
    }
    function onPlayerReady() {
      ytReady = true;
      clearTimeout(youtubeLoadTimeout);
      document.getElementById('listening-player-status').textContent = '';
      if (VideoController.isLocal) { ytPlayer.pauseVideo(); return; }
      ytPlayer.cueVideoById(selectedYoutubeData.videoId, currentSegmentTiming() ? currentSegmentTiming().start : 0);
      if (selectedYoutubeData && selectedYoutubeData.videoId) {
        fetchYoutubeTranscript(selectedYoutubeData.videoId);
      }
    }
    function onPlayerStateChange(event) {
      if (VideoController.isLocal) return;
      if (event.data === YT.PlayerState.PLAYING) {
        if (!isListeningVisible() || selectedListeningSubmode !== 'video') { ytPlayer.pauseVideo(); return; }
        startVideoWatcher();
      } else stopVideoWatcher();
    }
    function startVideoWatcher() {
      stopVideoWatcher();
      if (!currentSegment()) return;
      videoTimeCheckInterval = setInterval(() => {
        const seg = currentSegmentTiming();
        if (!isListeningVisible() || selectedListeningSubmode !== 'video') return pauseListeningMedia();
        if (seg && VideoController.getCurrentTime() >= seg.end) {
          stopVideoWatcher();
          VideoController.pause();
          VideoController.seekTo(seg.end, false);
          focusDictationInput();
        }
      }, 50);
    }
    function stopVideoWatcher() { clearInterval(videoTimeCheckInterval); videoTimeCheckInterval = null; }
    function activateDictationData() {
      currentSourceKey = sourceKey(activeVideoData);
      if (!listeningSessions[currentSourceKey] && activeVideoData.legacySessionKey && listeningSessions[activeVideoData.legacySessionKey]) {
        listeningSessions[currentSourceKey] = structuredClone(listeningSessions[activeVideoData.legacySessionKey]);
        writeListeningStore(LISTENING_STORAGE, listeningSessions);
      }
      const stored = listeningSessions[currentSourceKey];
      currentSegmentIndex = stored && Number.isInteger(stored.index) ? Math.max(0, Math.min(stored.index, activeVideoData.segments.length - 1)) : 0;
      sessionCompleted = Boolean(stored && stored.completed);
      loadSegment(currentSegmentIndex, false, true);
      if (sessionCompleted) showDictationSummary();
    }
    function persistDictationSession() {
      if (!currentSourceKey || !currentSegment()) return;
      const session = listeningSessions[currentSourceKey] || { outcomes: {} };
      session.outcomes = session.outcomes || {};
      Object.assign(session, { index: currentSegmentIndex, input: document.getElementById('dictation-input').value, assisted: segmentAssisted, unlocked: segmentUnlocked, completed: sessionCompleted });
      listeningSessions[currentSourceKey] = session;
      writeListeningStore(LISTENING_STORAGE, listeningSessions);
    }
    function loadSegment(index, andPlay = true, restore = false) {
      stopVideoWatcher();
      const seg = activeVideoData.segments[index];
      currentSegmentIndex = seg ? index : 0;
      segmentUnlocked = false; segmentAssisted = false;
      const input = document.getElementById('dictation-input');
      input.value = ''; input.disabled = !seg; input.readOnly = false; input.className = 'dictation-input-field';
      document.getElementById('spelling-hint-box').style.display = 'none';
      document.getElementById('dictation-success-box').style.display = 'none';
      document.getElementById('dictation-summary').hidden = true;
      const recTranscript = document.getElementById('listening-rec-transcript');
      if (recTranscript) recTranscript.hidden = true;
      const recRevealBtn = document.getElementById('btn-rec-reveal');
      if (recRevealBtn) recRevealBtn.textContent = 'Mostrar transcrição';
      document.getElementById('dictation-segment-label').textContent = seg ? 'FRASE ' + (index + 1) + ' / ' + activeVideoData.segments.length : 'SEM LEGENDA';
      document.getElementById('dictation-time-label').textContent = seg ? 'Trecho: ' + formatTime(seg.start) + ' – ' + formatTime(seg.end) : 'Importe uma legenda sincronizada para começar.';
      for (const btn of document.querySelectorAll('#submode-video-container .dictation-actions-row button, #listening-recognition-mode .listening-rec-primary-row button')) btn.disabled = !seg;
      document.getElementById('dictation-next-btn').textContent = index === activeVideoData.segments.length - 1 ? 'Concluir treino (Enter)' : 'Próxima frase (Enter)';
      updateDictationTimingLabels();
      if (!seg) { document.getElementById('dictation-word-slots').replaceChildren(); updateDictationStatus(); return; }
      const stored = restore && listeningSessions[currentSourceKey];
      if (stored) { input.value = stored.input || ''; segmentAssisted = Boolean(stored.assisted); }
      renderWordSlots(getCleanTargetTokens(input.value));
      if (stored && stored.unlocked && stored.outcomes && stored.outcomes[index]) handleSegmentSuccess(seg, stored.outcomes[index], true);
      VideoController.seekTo(currentSegmentTiming().start, andPlay);
      if (andPlay) { startVideoWatcher(); focusDictationInput(); }
      updateDictationStatus(); persistDictationSession();
    }
    function replayCurrentSegment() {
      const seg = currentSegment();
      if (!seg) return showToast('Importe uma legenda para treinar por trecho.', false);
      VideoController.seekTo(currentSegmentTiming().start, true); startVideoWatcher(); focusDictationInput();
    }
    function focusDictationInput() {
      if (isListeningVisible() && selectedListeningSubmode === 'video' && videoExerciseMode === 'dictation') {
        document.getElementById('dictation-input').focus({ preventScroll: true });
      }
    }
    function formatTime(seconds) {
      seconds = Math.max(0, Number(seconds) || 0);
      const totalMs = Math.round(seconds * 1000);
      return String(Math.floor(totalMs / 60000)).padStart(2, '0') + ':' + String(Math.floor(totalMs / 1000) % 60).padStart(2, '0') + '.' + String(totalMs % 1000).padStart(3, '0');
    }
    function normalizeDictationText(text) {
      return String(text || '').toLowerCase().replace(/[’‘]/g, "'").replace(/[^\p{L}\p{N}'\s]/gu, ' ').replace(/\s+/g, ' ').trim();
    }
    const CONTRACTION_MAP = {
      "don't": 'do not', dont: 'do not', "can't": 'cannot', cant: 'cannot', "won't": 'will not', wont: 'will not',
      "i'm": 'i am', im: 'i am', "you're": 'you are', youre: 'you are', "they're": 'they are', theyre: 'they are', "we're": 'we are',
      "isn't": 'is not', isnt: 'is not', "aren't": 'are not', arent: 'are not', "didn't": 'did not', didnt: 'did not',
      "doesn't": 'does not', doesnt: 'does not', "couldn't": 'could not', couldnt: 'could not', "wouldn't": 'would not', wouldnt: 'would not',
      "shouldn't": 'should not', shouldnt: 'should not', "i've": 'i have', ive: 'i have', "you've": 'you have', youve: 'you have',
      "they've": 'they have', theyve: 'they have', "we've": 'we have', weve: 'we have', "he's": 'he is', "she's": 'she is',
      "it's": 'it is', "there's": 'there is', "that's": 'that is', gonna: 'going to', wanna: 'want to', gotta: 'got to',
      "i'll": 'i will', "you'll": 'you will', "we'll": 'we will', "they'll": 'they will', "he'll": 'he will', "she'll": 'she will', "it'll": 'it will',
      "i'd": 'i would', "you'd": 'you would', "we'd": 'we would', "they'd": 'they would', "he'd": 'he would', "she'd": 'she would', "it'd": 'it would'
    };
    function expandContractions(text) {
      return text.split(' ').map(word => CONTRACTION_MAP[word] || word).join(' ').replace(/\bcan not\b/g, 'cannot');
    }
    function getCleanTargetTokens(text) { return expandContractions(normalizeDictationText(text)).split(' ').filter(Boolean); }
    function dictationTokenVariants(text) {
      let variants = [[]];
      for (const word of normalizeDictationText(text).split(' ').filter(Boolean)) {
        const ambiguous = word.match(/^(he|she|it|there|that)'s$|^(i|you|we|they|he|she|it)'d$/);
        const choices = ambiguous ? (ambiguous[1] ? [ambiguous[1] + ' is', ambiguous[1] + ' has'] : [ambiguous[2] + ' would', ambiguous[2] + ' had']) : [expandContractions(word)];
        variants = variants.flatMap(tokens => choices.map(choice => [...tokens, ...choice.split(' ')])).slice(0, 64);
      }
      return variants;
    }
    function alignDictationTokens(value, reference) {
      let best = null, bestScore = Infinity;
      for (const user of dictationTokenVariants(value)) for (const target of dictationTokenVariants(reference)) {
        const score = user.reduce((sum, word, i) => sum + (word === target[i] ? 0 : 1), 0) + Math.abs(target.length - user.length);
        if (score < bestScore) { best = { user, target }; bestScore = score; }
        if (score === 0) return best;
      }
      return best || { user: [], target: [] };
    }
    function calcLevenshtein(a, b) {
      let row = Array.from({ length: b.length + 1 }, (_, i) => i);
      for (let i = 1; i <= a.length; i++) {
        const next = [i];
        for (let j = 1; j <= b.length; j++) next[j] = Math.min(next[j - 1] + 1, row[j] + 1, row[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
        row = next;
      }
      return row[b.length];
    }
    function renderWordSlots(userTokens = [], activeTypo = null, targetOverride = null) {
      const container = document.getElementById('dictation-word-slots');
      container.replaceChildren();
      const seg = currentSegment();
      if (!seg) return false;
      const targets = targetOverride || getCleanTargetTokens(seg.en);
      targets.forEach((word, index) => {
        const span = document.createElement('span');
        const matched = userTokens[index] === word;
        span.className = 'word-slot ' + (matched ? 'completed' : userTokens[index] ? 'typo' : index === userTokens.length ? 'current' : 'pending');
        span.textContent = matched ? '✓ ' + word : userTokens[index] ? userTokens[index] : '_'.repeat(Math.max(2, Math.min(word.length, 18)));
        if (!matched && userTokens[index]) span.title = 'Palavra a conferir';
        container.appendChild(span);
      });
      if (userTokens.length > targets.length) {
        const extra = document.createElement('span'); extra.className = 'word-slot typo'; extra.textContent = 'Palavras extras: ' + userTokens.slice(targets.length).join(' '); container.appendChild(extra);
      }
      return targets.length > 0 && targets.length === userTokens.length && targets.every((word, i) => userTokens[i] === word);
    }
    function onDictationInput(value) {
      const seg = currentSegment();
      if (!seg || segmentUnlocked) return;
      const { user, target } = alignDictationTokens(value, seg.en);
      const matched = renderWordSlots(user, null, target);
      const input = document.getElementById('dictation-input');
      const hint = document.getElementById('spelling-hint-box'); hint.style.display = 'none';
      input.className = 'dictation-input-field';
      // Avoid giving away a word while the learner is still typing its prefix.
      const mismatch = user.findIndex((word, i) => word !== target[i]);
      if (mismatch >= 0 && target[mismatch]) {
        const word = user[mismatch], expected = target[mismatch];
        const finished = mismatch < user.length - 1 || /\s$/.test(value);
        if (finished && word.length >= 3 && expected.length >= 3 && calcLevenshtein(word, expected) <= 2) {
          document.getElementById('spelling-hint-text').textContent = 'Confira a ortografia da palavra ' + (mismatch + 1) + '. Use uma pista se precisar.';
          input.classList.add('almost'); hint.style.display = 'flex';
        }
      }
      if (matched) handleSegmentSuccess(seg, segmentAssisted ? 'assisted' : 'correct');
      persistDictationSession();
    }
    function handleSegmentSuccess(seg, outcome = 'correct', restoring = false) {
      segmentUnlocked = true;
      document.getElementById('dictation-input').className = 'dictation-input-field correct';
      document.getElementById('dictation-input').readOnly = true;
      document.getElementById('spelling-hint-box').style.display = 'none';
      document.getElementById('dictation-result-label').textContent = outcome === 'revealed' ? 'Frase revelada · ouça novamente e compare' : outcome === 'assisted' ? 'Concluída com ajuda' : 'Acertou sem pistas!';
      document.getElementById('dictation-revealed-en').textContent = seg.en;
      document.getElementById('dictation-revealed-pt').textContent = seg.pt || 'Tradução não fornecida para este trecho.';
      document.getElementById('dictation-success-box').style.display = 'flex';
      const session = listeningSessions[currentSourceKey] || { outcomes: {} };
      session.outcomes = session.outcomes || {}; session.outcomes[currentSegmentIndex] = outcome;
      listeningSessions[currentSourceKey] = session;
      updateDictationStatus();
      if (!restoring) persistDictationSession();
    }
    function nextDictationSegment() {
      if (!segmentUnlocked) return;
      document.getElementById('dictation-input').readOnly = false;
      if (currentSegmentIndex < activeVideoData.segments.length - 1) loadSegment(currentSegmentIndex + 1);
      else { sessionCompleted = true; VideoController.pause(); stopVideoWatcher(); persistDictationSession(); showDictationSummary(); }
    }
    function updateDictationStatus() {
      const outcomes = (listeningSessions[currentSourceKey] || {}).outcomes || {};
      const completed = Object.keys(outcomes).length;
      document.getElementById('dictation-session-status').textContent = activeVideoData.segments.length
        ? completed + ' / ' + activeVideoData.segments.length + ' trechos conferidos · salvo neste navegador'
        : 'Sem transcrição. Importe SRT/VTT correspondente ao vídeo; o app não inventa as falas.';
      document.getElementById('dictation-save-btn').disabled = !currentSegment();
    }
    function showDictationSummary() {
      const outcomes = Object.values((listeningSessions[currentSourceKey] || {}).outcomes || {});
      const summary = document.getElementById('dictation-summary');
      summary.hidden = false;
      summary.textContent = 'Treino concluído. Sem pistas: ' + outcomes.filter(x => x === 'correct').length + ' · Com ajuda: ' + outcomes.filter(x => x === 'assisted').length + ' · Reveladas: ' + outcomes.filter(x => x === 'revealed').length + '. Use “Recomeçar treino” para repetir.';
    }
    function restartDictationSession() {
      if (!currentSegment()) return;
      pauseListeningMedia();
      delete listeningSessions[currentSourceKey]; sessionCompleted = false;
      document.getElementById('dictation-input').readOnly = false;
      loadSegment(0, false);
    }
    function onDictationKey(event) {
      if (event.isComposing) return;
      if (event.altKey && event.key.toLowerCase() === 'r') { event.preventDefault(); replayCurrentSegment(); }
      else if (event.altKey && event.key.toLowerCase() === 'h') { event.preventDefault(); showNextWordHint(); }
      else if (event.key === 'Enter' && segmentUnlocked) { event.preventDefault(); nextDictationSegment(); }
    }
    function showNextWordHint() {
      const seg = currentSegment();
      if (!seg || segmentUnlocked) return;
      const input = document.getElementById('dictation-input');
      const { user, target } = alignDictationTokens(input.value, seg.en);
      let index = 0;
      while (index < target.length && user[index] === target[index]) index++;
      if (index >= target.length) return;
      segmentAssisted = true;
      // Replace the first mismatch, including incomplete words, without shifting contractions.
      user[index] = target[index];
      input.value = user.slice(0, Math.max(index + 1, user.length)).join(' ') + ' ';
      onDictationInput(input.value); focusDictationInput();
    }
    function giveUpAndReveal() {
      const seg = currentSegment();
      if (!seg || segmentUnlocked) return;
      segmentAssisted = true;
      renderWordSlots(getCleanTargetTokens(seg.en));
      handleSegmentSuccess(seg, 'revealed');
      // Revealing never silently adds a card to the user's collection.
    }
    function updatePendingListening() {
      const count = Object.keys(pendingListening).length;
      document.getElementById('listening-pending-count').textContent = count ? '(' + count + ')' : '(0)';
    }
    async function sendListeningPayload(payload) {
      const key = payload.id;
      if (sentListening[key]) { showToast('Este trecho já está na fila do Anki Hub.'); return true; }
      if (listeningSends.has(key)) return listeningSends.get(key);
      const request = (async () => {
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 15000);
        try {
          const response = await fetch('/api/evaluate', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload), signal: controller.signal });
          if (!response.ok) throw Error('HTTP ' + response.status);
          const result = await response.json();
          if (!result.success) throw Error(result.error || 'O servidor não confirmou o salvamento.');
          sentListening[key] = true; delete pendingListening[key];
          writeListeningStore(LISTENING_STORAGE + '_sent', sentListening);
          writeListeningStore(LISTENING_STORAGE + '_pending', pendingListening);
          updatePendingListening();
          showToast('Trecho adicionado à fila do Anki Hub. A criação do cartão ocorre no envio da fila.');
          fetchStatus();
          return true;
        } catch (error) {
          pendingListening[key] = payload;
          const saved = writeListeningStore(LISTENING_STORAGE + '_pending', pendingListening);
          updatePendingListening();
          showToast(saved ? 'Envio não confirmado. Trecho salvo neste navegador para reenvio.' : 'Envio não confirmado. Pendência mantida apenas nesta aba.', false);
          return false;
        } finally { clearTimeout(timeout); listeningSends.delete(key); }
      })();
      listeningSends.set(key, request);
      return request;
    }
    async function saveListeningSegment(seg, source) {
      if (!seg || !seg.en) return false;
      try {
        const res = await fetch('/api/listening-inject-anki', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            en: seg.en,
            pt: seg.pt || '',
            sourceTitle: String(source || 'Listening'),
          }),
        });
        const data = await res.json();
        if (!res.ok || !data.success) {
          showToast(data.error || 'Abra o Anki Desktop com AnkiConnect ativo para enviar este trecho.', false);
          return false;
        }
        showToast('Trecho enviado direto para o baralho de Listening no Anki (sem misturar no Vocabulário).');
        return true;
      } catch (_) {
        showToast('Não foi possível conectar ao servidor para enviar ao Anki.', false);
        return false;
      }
    }
    function saveCurrentSegmentToAnki() { return saveListeningSegment(currentSegment(), activeVideoData.videoId || activeVideoData.identity || activeVideoData.title); }
    async function retryPendingListening() {
      const pending = Object.values(pendingListening);
      if (!pending.length) return showToast('Nenhum envio pendente.');
      for (const payload of pending) await sendListeningPayload(payload);
    }
    function onSelectVideoPreset(key) {
      if (!VIDEO_PRESETS[key]) return showToast('Este treino aguarda validação da fonte e das legendas.', false);
      pauseListeningMedia(); selectedYoutubeData = structuredClone(VIDEO_PRESETS[key]);
      if (VideoController.isLocal) switchVideoSource('youtube');
      else { activeVideoData = selectedYoutubeData; activateDictationData(); }
      if (ytReady) ytPlayer.cueVideoById(activeVideoData.videoId);
      else initYouTubePlayer();
      if (activeVideoData && activeVideoData.videoId) {
        fetchYoutubeTranscript(activeVideoData.videoId);
      }
    }
    function loadVideoFromInput() {
      let url;
      try { url = new URL(document.getElementById('yt-url-input').value.trim()); }
      catch (_) { return showToast('Cole uma URL válida do YouTube.', false); }
      const host = url.hostname.toLowerCase();
      let id = null;
      if (['youtu.be', 'www.youtu.be'].includes(host)) id = url.pathname.split('/')[1];
      if (['youtube.com', 'www.youtube.com', 'm.youtube.com', 'www.youtube-nocookie.com'].includes(host)) {
        id = url.searchParams.get('v') || (/^\/(embed|shorts|live)\//.test(url.pathname) ? url.pathname.split('/')[2] : null);
      }
      if (!['http:', 'https:'].includes(url.protocol) || !/^[\w-]{11}$/.test(id || '')) return showToast('Link do YouTube inválido.', false);
      pauseListeningMedia();
      selectedYoutubeData = { videoId: id, title: 'Vídeo personalizado', segments: [] };
      if (VideoController.isLocal) switchVideoSource('youtube');
      else { activeVideoData = selectedYoutubeData; activateDictationData(); }
      if (ytReady) ytPlayer.cueVideoById(id); else initYouTubePlayer();
      showToast('Vídeo selecionado. Carregando legendas do YouTube...');
      fetchYoutubeTranscript(id);
    }

    // Real audio-only practice with optional time-aligned transcript.
    function listeningAudio() { return document.getElementById('listening-audio'); }
    function initListeningWaveform() {
      const container = document.getElementById('listening-waveform');
      if (container.children.length) return;
      for (let i = 0; i < 48; i++) { const bar = document.createElement('i'); bar.style.height = (10 + Math.abs(Math.sin(i * 1.9) * Math.cos(i * .32)) * 52) + 'px'; container.appendChild(bar); }
    }
    async function onListeningAudioSelected(event) {
      const file = event.target.files && event.target.files[0];
      if (!file) return;
      stopListeningAudio();
      const titleInput = document.getElementById('audio-title-input');
      const customTitle = (titleInput ? titleInput.value : '').trim();
      document.getElementById('listening-file-status').textContent = 'Salvando áudio na Biblioteca...';
      let finalUrl = '';
      try {
        const res = await fetch('/api/library/media/upload', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/octet-stream',
            'X-Filename': encodeURIComponent(file.name),
            'X-Title': encodeURIComponent(customTitle || file.name.replace(/\.[^.]+$/, '')),
            'X-Kind': 'audio',
          },
          body: file,
        });
        const up = await res.json();
        if (res.ok && up.success && up.item) {
          finalUrl = up.item.url;
          activeSavedAudioId = up.item.id;
          activeSavedAudioTitle = up.item.title;
          savedLibraryAudios = Array.isArray(up.items) ? up.items : savedLibraryAudios;
          renderLibraryAudios();
          if (titleInput) titleInput.value = '';
        }
      } catch (_) {}
      if (!finalUrl) {
        if (audioObjectURL && audioObjectURL.startsWith('blob:')) URL.revokeObjectURL(audioObjectURL);
        finalUrl = URL.createObjectURL(file);
        activeSavedAudioId = null;
        activeSavedAudioTitle = file.name;
      }
      audioObjectURL = finalUrl;
      audioTracks = []; audioTrackIndex = 0;
      const audio = listeningAudio(); audio.src = audioObjectURL; audio.load();
      document.getElementById('listening-player-title').textContent = activeSavedAudioTitle || file.name;
      document.getElementById('listening-file-status').textContent = 'Salvo em Meus Materiais: ' + (activeSavedAudioTitle || file.name) + ' · Anexe a legenda (.srt/.vtt) se quiser dividir por trechos.';
      hideListeningTranscript(); updateListeningTime();
      showToast('Áudio salvo na Biblioteca (Meus Materiais).');
    }
    function toggleListeningPlay() { listeningAudio().paused ? startListeningAudio() : stopListeningAudio(); }
    function startListeningAudio() {
      const audio = listeningAudio();
      if (!audio.src) return showToast('Escolha primeiro um arquivo de áudio ou vídeo.', false);
      const track = audioTracks[audioTrackIndex];
      if (audio.ended || (track && (audio.currentTime >= track.end || audio.currentTime < track.start))) audio.currentTime = track ? track.start : 0;
      audio.playbackRate = listeningRate;
      audio.play().catch(() => showToast('Não foi possível reproduzir este áudio. Verifique o formato.', false));
    }
    function stopListeningAudio() {
      const audio = listeningAudio();
      if (audio) audio.pause();
      const btn = document.getElementById('listening-play-btn');
      if (btn) { btn.textContent = '▶'; btn.setAttribute('aria-label', 'Reproduzir áudio'); }
    }
    function onListeningSeek(value) {
      const audio = listeningAudio(), seconds = Number(value);
      if (!Number.isFinite(audio.duration) || !Number.isFinite(seconds)) return;
      const track = audioTracks[audioTrackIndex];
      audio.currentTime = track ? Math.max(track.start, Math.min(track.end, seconds)) : Math.max(0, Math.min(audio.duration, seconds));
      updateListeningTime();
    }
    function seekListeningDelta(delta) { onListeningSeek(listeningAudio().currentTime + delta); }
    function updateListeningTime() {
      const audio = listeningAudio();
      const duration = Number.isFinite(audio.duration) ? audio.duration : 0;
      const seek = document.getElementById('listening-seek');
      seek.max = duration; seek.value = audio.currentTime || 0;
      const clock = seconds => { const n = Math.floor(seconds || 0); return String(Math.floor(n / 60)).padStart(2, '0') + ':' + String(n % 60).padStart(2, '0'); };
      document.getElementById('listening-elapsed').textContent = clock(audio.currentTime);
      document.getElementById('listening-total').textContent = clock(duration);
      const bars = document.querySelectorAll('#listening-waveform i');
      bars.forEach((bar, i) => bar.classList.toggle('played', duration > 0 && i < bars.length * audio.currentTime / duration));
      document.getElementById('listening-track-label').textContent = audioTracks.length ? 'TRECHO ' + (audioTrackIndex + 1) + ' / ' + audioTracks.length : 'ARQUIVO LOCAL';
      document.getElementById('listening-session-metric').textContent = audioTracks.length ? (audioTrackIndex + 1) + ' / ' + audioTracks.length + ' trechos' : 'Sem legenda';
      document.getElementById('listening-session-progress').style.width = audioTracks.length ? ((audioTrackIndex + 1) / audioTracks.length * 100) + '%' : '0%';
      const track = audioTracks[audioTrackIndex];
      if (track && audio.currentTime >= track.end && !audio.paused) stopListeningAudio();
    }
    function cycleListeningSpeed() {
      listeningRate = listeningRate === 1 ? 1.25 : listeningRate === 1.25 ? 1.5 : listeningRate === 1.5 ? .75 : 1;
      listeningAudio().playbackRate = listeningRate;
      document.getElementById('listening-speed-btn').textContent = listeningRate + '×';
    }
    function hideListeningTranscript() {
      document.getElementById('listening-transcript-box').style.display = 'none';
      document.getElementById('btn-reveal-transcript').textContent = 'Revelar transcrição';
      document.getElementById('btn-reveal-transcript').setAttribute('aria-expanded', 'false');
      document.getElementById('btn-save-listening-anki').disabled = !audioTracks[audioTrackIndex];
    }
    function toggleListeningReveal() {
      const track = audioTracks[audioTrackIndex];
      if (!track) return showToast('Importe uma transcrição SRT/VTT para este áudio.', false);
      const box = document.getElementById('listening-transcript-box');
      const reveal = box.style.display === 'none';
      box.style.display = reveal ? 'block' : 'none';
      document.getElementById('listening-sentence-en').textContent = track.en;
      document.getElementById('listening-sentence-pt').textContent = track.pt || '';
      const btn = document.getElementById('btn-reveal-transcript');
      btn.textContent = reveal ? 'Ocultar transcrição' : 'Revelar transcrição'; btn.setAttribute('aria-expanded', String(reveal));
    }
    function saveListeningToAnki() { return saveListeningSegment(audioTracks[audioTrackIndex], document.getElementById('listening-file-status').textContent); }
    function selectListeningTrack(index) {
      const track = audioTracks[index];
      if (!track) return;
      stopListeningAudio(); audioTrackIndex = index;
      const audio = listeningAudio();
      if (audio.readyState >= 1) audio.currentTime = track.start;
      hideListeningTranscript(); updateListeningTime();
    }
    function stepListeningTrack(delta) { selectListeningTrack(audioTrackIndex + delta); }
    function restartListeningSession() {
      stopListeningAudio();
      if (audioTracks.length) selectListeningTrack(0); else if (listeningAudio().readyState >= 1) listeningAudio().currentTime = 0;
      hideListeningTranscript(); updateListeningTime();
    }
    window.addEventListener('DOMContentLoaded', () => {
      initListeningWaveform(); updatePendingListening(); activateDictationData();
      const audio = listeningAudio();
      audio.addEventListener('timeupdate', updateListeningTime);
      audio.addEventListener('loadedmetadata', updateListeningTime);
      audio.addEventListener('ended', stopListeningAudio);
      audio.addEventListener('pause', stopListeningAudio);
      audio.addEventListener('play', () => {
        const btn = document.getElementById('listening-play-btn'); btn.textContent = 'Ⅱ'; btn.setAttribute('aria-label', 'Pausar áudio');
      });
      audio.addEventListener('error', () => { stopListeningAudio(); showToast('O navegador não conseguiu abrir este áudio.', false); });
      updateListeningTime();
    });
    document.addEventListener('visibilitychange', () => {
      if (document.hidden && !(selectedListeningSubmode === 'podcast' && podcastPlaying)) {
        pauseListeningMedia();
      }
    });
    window.addEventListener('pagehide', pauseListeningMedia);

    // ==========================================
    // SUBMODO 3: PODCAST CONTINUO DE IMERSAO + MEDIASESSION API
    // ==========================================
    let podcastTracks = [];
    let podcastIndex = 0;
    let podcastPlaying = false;
    let podcastPass = 1;
    let podcastRate = 1.0;
    let podcastBlind = false;
    let podcastTimer = null;
    let podcastActiveUtterance = null;

    function escapeHtmlSafe(str) {
      return String(str || '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
    }

    async function loadImmersionPlaylist(notifyUser = false) {
      stopPodcastPlayback();
      const srcEl = document.getElementById('podcast-source-select');
      const source = srcEl ? srcEl.value : 'gaps';
      const deckSel = document.getElementById('select-subdeck');
      const subdeck = deckSel ? deckSel.value : '01k';
      try {
        const resp = await fetch(`/api/immersion-playlist?source=${encodeURIComponent(source)}&subdeck=${encodeURIComponent(subdeck)}&limit=45`);
        const data = await resp.json();
        podcastTracks = (data && Array.isArray(data.tracks)) ? data.tracks : [];
        podcastIndex = 0;
        podcastPass = 1;
        renderPodcastState();
        renderPodcastQueue();
        if (notifyUser) showToast(`${podcastTracks.length} faixas carregadas na playlist de imersao.`);
      } catch (err) {
        showToast('Falha ao carregar playlist de imersao.', false);
      }
    }

    function renderPodcastQueue() {
      const box = document.getElementById('podcast-queue-list');
      if (!box) return;
      if (!podcastTracks.length) {
        box.innerHTML = '<div style="color: var(--muted); font-size: 12px;">Nenhuma faixa encontrada para este filtro.</div>';
        return;
      }
      box.innerHTML = podcastTracks.map((tr, i) => {
        const active = i === podcastIndex;
        return `<button type="button" onclick="selectPodcastTrack(${i})" style="text-align: left; padding: 8px 10px; border-radius: 8px; border: 1px solid ${active ? 'var(--cyan)' : 'var(--line)'}; background: ${active ? 'rgba(101, 225, 216, 0.10)' : 'rgba(255,255,255,0.02)'}; display: flex; justify-content: space-between; align-items: center; gap: 8px;">
          <span style="overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: ${active ? '700' : '500'}; color: ${active ? 'var(--cyan)' : 'var(--text)'};">${String(i + 1).padStart(2, '0')}. ${escapeHtmlSafe(tr.word)}</span>
          <span style="font-size: 10px; color: var(--muted); text-transform: uppercase;">${escapeHtmlSafe(tr.subdeck)}</span>
        </button>`;
      }).join('');
    }

    function renderPodcastState() {
      const total = podcastTracks.length;
      const tr = podcastTracks[podcastIndex];
      const counter = document.getElementById('podcast-track-counter');
      const wordBadge = document.getElementById('podcast-word-badge');
      const srcTag = document.getElementById('podcast-audio-source-tag');
      const enEl = document.getElementById('podcast-sentence-en');
      const ptEl = document.getElementById('podcast-sentence-pt');
      const metricEl = document.getElementById('podcast-session-metric');
      const progEl = document.getElementById('podcast-session-progress');
      const passEl = document.getElementById('podcast-pass-indicator');

      if (!tr) {
        if (counter) counter.textContent = 'FAIXA 00 / 00';
        if (enEl) enEl.textContent = 'Nenhuma frase disponivel no filtro atual.';
        if (ptEl) ptEl.textContent = 'Selecione outro filtro de origem acima.';
        if (metricEl) metricEl.innerHTML = '0 <small>/ 0 faixas</small>';
        if (progEl) progEl.style.width = '0%';
        return;
      }

      const maxPasses = Number(document.getElementById('podcast-repeat-select')?.value || 2);
      if (counter) counter.textContent = `FAIXA ${String(podcastIndex + 1).padStart(2, '0')} / ${String(total).padStart(2, '0')}`;
      if (passEl) passEl.textContent = podcastPlaying ? `Escuta ${podcastPass} de ${maxPasses}` : 'Pausado';
      if (wordBadge) wordBadge.textContent = `${tr.word}${tr.ipa ? ' /' + tr.ipa + '/' : ''} · ${(tr.subdeck || '').toUpperCase()}`;
      if (srcTag) {
        srcTag.textContent = tr.audio_type === 'sentence_native' ? 'Frase Nativa' : (tr.audio_type === 'word_native' ? 'Voz Dicionario + TTS' : 'Sintese Nativa');
      }
      if (enEl) enEl.textContent = podcastBlind ? '● ● ●   Modo Cego Ativo — Foque 100% na compreensao auditiva   ● ● ●' : tr.en;
      if (ptEl) ptEl.textContent = podcastBlind ? 'Clique em Mostrar Texto caso precise conferir a transcricao.' : (tr.pt || tr.def_en || '');
      if (metricEl) metricEl.innerHTML = `${podcastIndex + 1} <small>/ ${total} faixas</small>`;
      if (progEl) progEl.style.width = `${Math.round(((podcastIndex + 1) / total) * 100)}%`;
      updatePodcastMediaSession(tr);
    }

    function updatePodcastMediaSession(tr) {
      if (!('mediaSession' in navigator) || !tr) return;
      try {
        navigator.mediaSession.metadata = new MediaMetadata({
          title: podcastBlind ? `Faixa ${podcastIndex + 1} (${tr.subdeck.toUpperCase()})` : `${tr.word} — ${tr.en}`,
          artist: 'Lexis Immersion Studio',
          album: `Deck ${(tr.subdeck || 'Lexis').toUpperCase()} · Comprehensible Input`
        });
        navigator.mediaSession.playbackState = podcastPlaying ? 'playing' : 'paused';
        navigator.mediaSession.setActionHandler('play', () => { if (!podcastPlaying) startPodcastPlayback(); });
        navigator.mediaSession.setActionHandler('pause', () => { if (podcastPlaying) stopPodcastPlayback(); });
        navigator.mediaSession.setActionHandler('previoustrack', () => stepPodcastTrack(-1));
        navigator.mediaSession.setActionHandler('nexttrack', () => stepPodcastTrack(1));
      } catch (_) {}
    }

    function togglePodcastPlayback() {
      if (podcastPlaying) stopPodcastPlayback();
      else startPodcastPlayback();
    }

    function startPodcastPlayback() {
      if (!podcastTracks.length) {
        loadImmersionPlaylist().then(() => { if (podcastTracks.length) startPodcastPlayback(); });
        return;
      }
      podcastPlaying = true;
      const btn = document.getElementById('podcast-play-btn');
      if (btn) { btn.textContent = 'Ⅱ'; btn.setAttribute('aria-label', 'Pausar imersao'); }
      renderPodcastState();
      playCurrentPodcastPass();
    }

    function stopPodcastPlayback() {
      podcastPlaying = false;
      if (podcastTimer) { clearTimeout(podcastTimer); podcastTimer = null; }
      const audioEl = document.getElementById('podcast-audio-el');
      if (audioEl) { audioEl.onended = null; audioEl.onerror = null; audioEl.pause(); }
      if ('speechSynthesis' in window) { try { window.speechSynthesis.cancel(); } catch (_) {} }
      const btn = document.getElementById('podcast-play-btn');
      if (btn) { btn.textContent = '▶'; btn.setAttribute('aria-label', 'Iniciar imersao'); }
      const passEl = document.getElementById('podcast-pass-indicator');
      if (passEl) passEl.textContent = 'Pausado';
      if ('mediaSession' in navigator) { try { navigator.mediaSession.playbackState = 'paused'; } catch (_) {} }
    }

    function scheduleNextPodcastStep() {
      if (!podcastPlaying) return;
      const maxPasses = Number(document.getElementById('podcast-repeat-select')?.value || 2);
      const gapMs = Number(document.getElementById('podcast-gap-select')?.value || 2500);
      const passEl = document.getElementById('podcast-pass-indicator');
      if (podcastPass < maxPasses) {
        podcastPass += 1;
        if (passEl) passEl.textContent = `Pausa reflexiva (${(gapMs / 1000).toFixed(1)}s) -> Repeticao ${podcastPass}/${maxPasses}`;
        podcastTimer = setTimeout(() => { if (podcastPlaying) playCurrentPodcastPass(); }, gapMs);
      } else {
        podcastPass = 1;
        podcastIndex = (podcastIndex + 1) % podcastTracks.length;
        if (passEl) passEl.textContent = `Intervalo (${(gapMs / 1000).toFixed(1)}s) -> Proxima faixa`;
        podcastTimer = setTimeout(() => {
          if (!podcastPlaying) return;
          renderPodcastState();
          renderPodcastQueue();
          playCurrentPodcastPass();
        }, gapMs);
      }
    }

    function speakSentenceFallback(text, onDone) {
      if (!('speechSynthesis' in window)) { onDone(); return; }
      try {
        window.speechSynthesis.cancel();
        const utt = new SpeechSynthesisUtterance(text);
        utt.lang = 'en-US';
        utt.rate = podcastRate;
        podcastActiveUtterance = utt;
        utt.onend = () => { podcastActiveUtterance = null; onDone(); };
        utt.onerror = () => { podcastActiveUtterance = null; onDone(); };
        window.speechSynthesis.speak(utt);
      } catch (_) {
        onDone();
      }
    }

    function playCurrentPodcastPass() {
      if (!podcastPlaying) return;
      const tr = podcastTracks[podcastIndex];
      if (!tr) { stopPodcastPlayback(); return; }
      renderPodcastState();
      const audioEl = document.getElementById('podcast-audio-el');

      if (tr.audio_url && tr.audio_type === 'sentence_native' && audioEl) {
        audioEl.src = tr.audio_url;
        audioEl.playbackRate = podcastRate;
        audioEl.onended = () => scheduleNextPodcastStep();
        audioEl.onerror = () => speakSentenceFallback(tr.en, scheduleNextPodcastStep);
        audioEl.play().catch(() => speakSentenceFallback(tr.en, scheduleNextPodcastStep));
      } else if (tr.audio_url && tr.audio_type === 'word_native' && audioEl && podcastPass === 1) {
        audioEl.src = tr.audio_url;
        audioEl.playbackRate = podcastRate;
        audioEl.onended = () => {
          if (!podcastPlaying) return;
          setTimeout(() => { if (podcastPlaying) speakSentenceFallback(tr.en, scheduleNextPodcastStep); }, 350);
        };
        audioEl.onerror = () => speakSentenceFallback(tr.en, scheduleNextPodcastStep);
        audioEl.play().catch(() => speakSentenceFallback(tr.en, scheduleNextPodcastStep));
      } else {
        speakSentenceFallback(tr.en, scheduleNextPodcastStep);
      }
    }

    function selectPodcastTrack(idx) {
      if (idx < 0 || idx >= podcastTracks.length) return;
      const wasPlaying = podcastPlaying;
      stopPodcastPlayback();
      podcastIndex = idx;
      podcastPass = 1;
      renderPodcastState();
      renderPodcastQueue();
      if (wasPlaying) startPodcastPlayback();
    }

    function stepPodcastTrack(delta) {
      if (!podcastTracks.length) return;
      const next = (podcastIndex + delta + podcastTracks.length) % podcastTracks.length;
      selectPodcastTrack(next);
    }

    function cyclePodcastSpeed() {
      const speeds = [1.0, 0.85, 1.15];
      podcastRate = speeds[(speeds.indexOf(podcastRate) + 1) % speeds.length];
      const btn = document.getElementById('podcast-speed-btn');
      if (btn) btn.textContent = podcastRate.toFixed(2).replace(/\.00$/, '.0') + 'x';
      const audioEl = document.getElementById('podcast-audio-el');
      if (audioEl) audioEl.playbackRate = podcastRate;
    }

    function togglePodcastBlindMode() {
      podcastBlind = !podcastBlind;
      const btn = document.getElementById('podcast-blind-btn');
      if (btn) btn.textContent = podcastBlind ? 'Mostrar Texto (Transcricao)' : 'Ocultar Texto (Modo Cego)';
      renderPodcastState();
    }

    function onPodcastConfigChange() {
      podcastPass = 1;
      renderPodcastState();
    }

    async function flagCurrentPodcastTrackAsGap() {
      const tr = podcastTracks[podcastIndex];
      if (!tr) return;
      try {
        const res = await fetch('/api/evaluate', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            id: `${tr.word.toLowerCase()}_immersion`,
            word: tr.word,
            status: 'desconhecido',
            pos: tr.pos || 'IMMERSION',
            subdeck: tr.subdeck || '01k',
            definition_en: tr.def_en || tr.en,
            definition_pt: tr.pt || '',
            example_1: tr.en
          })
        });
        const data = await res.json();
        if (data && data.success) {
          showToast(`"${tr.word}" enviado para a Fila prioritaria do Anki.`);
          fetchStatus();
        }
      } catch (_) {
        showToast('Nao foi possivel registrar o termo agora.', false);
      }
    }

    // ==========================================
    // MODULO 3: ANKI HUB COMMAND CENTER
    // ==========================================
    function playHubAudioUrl(url) {
      if (!url) return;
      try {
        if (currentAudioObj) currentAudioObj.pause();
        currentAudioObj = new Audio(url);
        currentAudioObj.play().catch(() => showToast('Audio indisponivel localmente.', false));
      } catch (_) {}
    }

    async function loadAnkiHubModule(notifyUser = false) {
      try {
        const res = await fetch('/api/anki-hub');
        const data = await res.json();
        if (!data || !data.success) return;

        const stEl = document.getElementById('hub-kpi-anki-status');
        const subEl = document.getElementById('hub-kpi-anki-sub');
        if (stEl) {
          stEl.textContent = data.anki_connected ? `Online (v${data.anki_version || 6})` : 'Anki Desktop Fechado';
          stEl.style.color = data.anki_connected ? '#34d399' : 'var(--amber)';
        }
        if (subEl) {
          subEl.textContent = data.anki_connected
            ? `${data.deck_card_count !== null ? data.deck_card_count + ' cartoes ativos no baralho' : 'AnkiConnect pronto em 127.0.0.1:8765'}`
            : 'Abra o Anki com AnkiConnect para injetar os Gaps prontos';
        }

        document.getElementById('hub-kpi-ready').textContent = data.pipeline.ready_count;
        document.getElementById('hub-kpi-waiting').textContent = data.pipeline.waiting_count;
        document.getElementById('hub-kpi-injected').textContent = data.pipeline.injected_count;
        const injBtn = document.getElementById('hub-btn-inject');
        if (injBtn) {
          const rdy = data.pipeline.ready_count || 0;
          injBtn.textContent = rdy > 0 ? `Injetar no Anki (${rdy} prontos)` : 'Injetar no Anki';
        }

        const tbody = document.getElementById('hub-ready-tbody');
        if (tbody) {
          if (!data.top_ready.length) {
            tbody.innerHTML = '<tr><td colspan="4" style="padding: 18px 6px; color: var(--muted); text-align: center;">Nenhum Gap pendente com frase pronta no momento.</td></tr>';
          } else {
            tbody.innerHTML = data.top_ready.map(item => {
              const safeAudio = item.audio_url ? item.audio_url.replace(/'/g, "\\'") : '';
              return `<tr style="border-bottom: 1px solid var(--line);">
                <td style="padding: 9px 6px;"><span class="subdeck-badge">${escapeHtmlSafe((item.subdeck || '').toUpperCase())}</span></td>
                <td style="padding: 9px 6px; font-weight: 700; color: var(--text);">${escapeHtmlSafe(item.termo_display)} <small style="color: var(--muted); font-weight: 400;">${escapeHtmlSafe(item.pos)}</small></td>
                <td style="padding: 9px 6px; color: var(--text); font-size: 12px;">${escapeHtmlSafe(item.frase)}<div style="color: var(--muted); font-size: 11px; margin-top: 2px;">${escapeHtmlSafe(item.definicao_pt || item.definicao)}</div></td>
                <td style="padding: 9px 6px; text-align: right;">${safeAudio ? `<button type="button" class="dictation-btn" style="padding: 3px 8px; font-size: 11px;" onclick="playHubAudioUrl('${safeAudio}')">Ouvir</button>` : '<span style="color: var(--muted); font-size: 11px;">--</span>'}</td>
              </tr>`;
            }).join('');
          }
        }

        const injBox = document.getElementById('hub-injected-list');
        if (injBox) {
          if (!data.recent_injected.length) {
            injBox.innerHTML = '<div style="color: var(--muted); font-size: 12px; padding: 12px 0;">Nenhuma injecao registrada ainda no mapa local.</div>';
          } else {
            injBox.innerHTML = data.recent_injected.slice(0, 14).map(it => {
              const dt = (it.injetado_em || it.confirmado_em || '').slice(0, 10) || 'Vinculado';
              return `<div style="padding: 10px 12px; border: 1px solid var(--line); border-radius: 8px; background: rgba(255,255,255,0.02);">
                <div style="display: flex; justify-content: space-between; align-items: center;">
                  <strong style="color: var(--text); font-size: 13px;">${escapeHtmlSafe(it.termo_display)}</strong>
                  <span style="font-size: 10px; color: var(--blue); border: 1px solid rgba(128,184,255,0.3); padding: 1px 6px; border-radius: 4px;">${escapeHtmlSafe(dt)}</span>
                </div>
                <div style="font-size: 11px; color: var(--muted); margin-top: 4px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;">${escapeHtmlSafe(it.frase || it.definicao)}</div>
              </div>`;
            }).join('');
          }
        }

        if (notifyUser) showToast('Status do Anki Hub atualizado.');
      } catch (_) {
        showToast('Erro ao consultar /api/anki-hub.', false);
      }
    }

    async function hubEnrichGaps() {
      const btn = document.getElementById('hub-btn-enrich');
      if (btn) btn.disabled = true;
      await enrichAllGaps();
      await loadAnkiHubModule();
      if (btn) btn.disabled = false;
    }

    async function hubSyncCloud() {
      const btn = document.getElementById('hub-btn-sync');
      if (btn) btn.disabled = true;
      await syncWithCloud();
      await loadAnkiHubModule();
      if (btn) btn.disabled = false;
    }

    async function hubInjectAnki() {
      const btn = document.getElementById('hub-btn-inject');
      const qty = document.getElementById('hub-inject-limit')?.value || '10';
      if (btn) btn.disabled = true;
      showToast('Executando injecao cirurgica no Anki via AnkiConnect...');
      try {
        const res = await fetch('/api/inject-anki', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ limit: qty })
        });
        const data = await res.json();
        if (data && data.success) {
          showToast(data.message || 'Cartoes injetados com sucesso.');
          await fetchStatus();
          await loadAnkiHubModule();
        } else {
          showToast((data && (data.message || data.error)) || 'Abra o Anki Desktop para concluir a injecao.', false);
        }
      } catch (_) {
        showToast('Erro de comunicacao com o servidor local.', false);
      } finally {
        if (btn) btn.disabled = false;
      }
    }

    // ==========================================
    // MODULO 4: ANALYTICS & COBERTURA CEFR
    // ==========================================
    function jumpToDeckFromAnalytics(subdeck) {
      const sel = document.getElementById('select-subdeck');
      if (sel) {
        sel.value = subdeck;
        onSubdeckChange();
      }
      switchModule('vocab');
    }

    function launchHighLeverageSprint(subdeck) {
      const sel = document.getElementById('select-subdeck');
      if (sel) {
        sel.value = subdeck;
        onSubdeckChange();
      }
      switchView('focus');
      showToast(`Sprint iniciado em ${subdeck.toUpperCase()} · Modo Foco ativo.`);
    }

    function launchImmersionOnGaps() {
      switchModule('listening');
      switchListeningSubmode('podcast');
      const srcEl = document.getElementById('podcast-source-select');
      if (srcEl) srcEl.value = 'gaps';
      loadImmersionPlaylist(true);
    }

    let lastAnalyticsData = null;
    let currentAnalyticsView = "bars";
    let analyticsTimelineStyle = "bars";

    function switchAnalyticsView(mode) {
      currentAnalyticsView = mode || "bars";
      document.querySelectorAll("#ana-view-tabs .mode-pill-btn").forEach((btn) => {
        btn.classList.toggle("active", btn.dataset.anaView === currentAnalyticsView);
      });
      if (lastAnalyticsData) renderAnalyticsMainView(lastAnalyticsData);
    }

    function toggleAnalyticsTimelineStyle() {
      analyticsTimelineStyle = analyticsTimelineStyle === "bars" ? "line" : "bars";
      const btn = document.getElementById("ana-tl-toggle");
      if (btn) btn.textContent = analyticsTimelineStyle === "bars" ? "Ver Linha" : "Ver Barras";
      if (lastAnalyticsData) renderAnalyticsTimeline(lastAnalyticsData.daily_timeline || []);
    }

    function renderAnalyticsBandRow(b) {
      const t = Math.max(1, b.total || 1);
      const pKnown = Math.min(100, (b.known / t) * 100);
      const pGaps = Math.min(100 - pKnown, (b.gaps / t) * 100);
      const pDoubts = Math.min(100 - pKnown - pGaps, (b.doubts / t) * 100);
      return `<div class="ana-band-row" role="button" tabindex="0" onclick="jumpToDeckFromAnalytics('${escapeHtmlSafe(b.subdeck)}')" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();jumpToDeckFromAnalytics('${escapeHtmlSafe(b.subdeck)}');}">
        <div style="display: flex; justify-content: space-between; align-items: center; font-size: 12px; margin-bottom: 6px; gap: 8px;">
          <div>
            <strong style="color: var(--text);">${escapeHtmlSafe(b.subdeck.toUpperCase())}</strong>
            <span style="color: var(--cyan); font-size: 11px; margin-left: 6px; font-weight: 600;">${escapeHtmlSafe(b.cefr_code)}</span>
            <span style="color: var(--muted); font-size: 11px; margin-left: 6px;">${escapeHtmlSafe(b.label)}</span>
          </div>
          <span class="tnum" style="font-family: var(--font-mono); font-size: 11px; color: var(--muted); white-space: nowrap;">${b.evaluated}/${b.total} (${b.percent}%) <span style="color: var(--cyan); margin-left: 6px; font-family: var(--font-body); font-weight: 600;">Estudar</span></span>
        </div>
        <div class="ana-track">
          <span style="width: ${pKnown.toFixed(1)}%; background: var(--color-known);"></span>
          <span style="width: ${pGaps.toFixed(1)}%; background: var(--color-unknown);"></span>
          <span style="width: ${pDoubts.toFixed(1)}%; background: var(--color-doubt);"></span>
        </div>
      </div>`;
    }

    function renderAnalyticsRadarSvg(bands) {
      if (!bands.length) return "";
      const cx = 210, cy = 180, rMax = 128;
      const n = bands.length;
      const angleFor = (i) => (-Math.PI / 2) + (2 * Math.PI * i) / n;
      const pt = (i, pct) => {
        const rad = (Math.max(4, Math.min(100, pct)) / 100) * rMax;
        const a = angleFor(i);
        return [cx + Math.cos(a) * rad, cy + Math.sin(a) * rad];
      };

      const rings = [25, 50, 75, 100].map((lvl) => {
        const pts = bands.map((_, i) => pt(i, lvl).map(v => v.toFixed(1)).join(",")).join(" ");
        return `<polygon points="${pts}" fill="none" stroke="var(--line)" stroke-width="1"/>`;
      }).join("");

      const spokes = bands.map((b, i) => {
        const [x2, y2] = pt(i, 100);
        const [lx, ly] = [cx + Math.cos(angleFor(i)) * (rMax + 22), cy + Math.sin(angleFor(i)) * (rMax + 20)];
        return `<line x1="${cx}" y1="${cy}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}" stroke="var(--line)" stroke-width="1"/>
          <text x="${lx.toFixed(1)}" y="${ly.toFixed(1)}" text-anchor="middle" dominant-baseline="middle" fill="var(--muted)" font-size="11" font-weight="600" style="cursor:pointer;" onclick="jumpToDeckFromAnalytics('${escapeHtmlSafe(b.subdeck)}')">${escapeHtmlSafe(b.subdeck.toUpperCase())}</text>`;
      }).join("");

      const evalPoly = bands.map((b, i) => pt(i, b.percent || 0).map(v => v.toFixed(1)).join(",")).join(" ");
      const knownPoly = bands.map((b, i) => {
        const kPct = b.total ? (b.known / b.total) * 100 : 0;
        return pt(i, kPct).map(v => v.toFixed(1)).join(",");
      }).join(" ");

      const nodes = bands.map((b, i) => {
        const [x, y] = pt(i, b.percent || 0);
        return `<circle class="ana-radar-node" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="4.5" fill="var(--cyan)" stroke="var(--card)" stroke-width="1.5" onclick="jumpToDeckFromAnalytics('${escapeHtmlSafe(b.subdeck)}')">
          <title>${escapeHtmlSafe(b.subdeck.toUpperCase())} (${escapeHtmlSafe(b.cefr_code)}): ${b.percent}% avaliado · ${b.known} conhecidos · ${b.gaps} gaps</title>
        </circle>`;
      }).join("");

      return `<div class="ana-svg-stage">
        <svg viewBox="0 0 420 365" style="max-width: 440px;" role="img" aria-label="Gráfico Radar CEFR de cobertura léxica">
          ${rings}
          ${spokes}
          <polygon points="${evalPoly}" fill="color-mix(in oklab, var(--cyan) 20%, transparent)" stroke="var(--cyan)" stroke-width="2"/>
          <polygon points="${knownPoly}" fill="color-mix(in oklab, var(--color-known) 24%, transparent)" stroke="var(--color-known)" stroke-width="2"/>
          ${nodes}
        </svg>
        <div class="ana-legend-row">
          <span class="ana-legend-item"><span class="ana-legend-dot" style="background: var(--cyan);"></span>Cobertura Avaliada (%)</span>
          <span class="ana-legend-item"><span class="ana-legend-dot" style="background: var(--color-known);"></span>Domínio Direto (Conhecidos %)</span>
          <span class="ana-legend-item" style="color: var(--dim);">Clique em qualquer eixo para abrir o deck</span>
        </div>
      </div>`;
    }

    function renderAnalyticsHeatmap(bands) {
      const cells = bands.map((b) => {
        const pct = Number(b.percent || 0);
        const mastery = b.evaluated > 0 ? Math.round((b.known / b.evaluated) * 100) : 0;
        const mixPct = Math.min(34, Math.max(4, Math.round(pct * 0.34)));
        const tintColor = pct >= 50 ? "var(--color-known)" : (pct > 0 ? "var(--cyan)" : "var(--text)");
        const bgStyle = pct > 0
          ? `background: color-mix(in oklab, ${tintColor} ${mixPct}%, var(--surface));`
          : `background: var(--surface);`;
        return `<div class="ana-heatmap-cell" style="${bgStyle}" onclick="jumpToDeckFromAnalytics('${escapeHtmlSafe(b.subdeck)}')">
          <div style="display: flex; justify-content: space-between; align-items: center;">
            <strong style="font-size: 13px;">${escapeHtmlSafe(b.subdeck.toUpperCase())} <span style="color: var(--cyan); font-weight: 600; font-size: 11px; margin-left: 4px;">${escapeHtmlSafe(b.cefr_code)}</span></strong>
            <span style="font-size: 11px; color: var(--muted); font-family: var(--font-mono);">${b.evaluated}/${b.total}</span>
          </div>
          <div style="display: flex; align-items: baseline; justify-content: space-between;">
            <span class="ana-heatmap-pct" style="color: ${pct >= 50 ? 'var(--color-known)' : 'var(--text)'};">${pct}%</span>
            <span style="font-size: 11px; color: var(--muted);">Acerto: <strong style="color: var(--text);">${mastery}%</strong> · Gaps: <strong style="color: var(--color-unknown);">${b.gaps}</strong></span>
          </div>
          <div style="font-size: 11px; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis;">${escapeHtmlSafe(b.label)}</div>
        </div>`;
      }).join("");
      return `<div class="ana-heatmap-grid">${cells}</div>`;
    }

    function renderAnalyticsCurveSvg(bands) {
      if (!bands.length) return "";
      const w = 540, h = 270, padL = 38, padR = 16, padT = 20, padB = 34;
      const plotW = w - padL - padR;
      const plotH = h - padT - padB;
      const xFor = (i) => padL + (bands.length === 1 ? plotW / 2 : (i / (bands.length - 1)) * plotW);
      const yFor = (pct) => padT + plotH - (Math.min(100, Math.max(0, pct)) / 100) * plotH;

      const gridLines = [0, 25, 50, 75, 100].map((v) => {
        const y = yFor(v).toFixed(1);
        return `<line x1="${padL}" y1="${y}" x2="${w - padR}" y2="${y}" stroke="var(--line)" stroke-width="1"/>
          <text x="${padL - 8}" y="${y}" text-anchor="end" dominant-baseline="middle" fill="var(--dim)" font-size="10">${v}%</text>`;
      }).join("");

      const evalPts = bands.map((b, i) => [xFor(i), yFor(b.percent || 0)]);
      const knownPts = bands.map((b, i) => [xFor(i), yFor(b.total ? (b.known / b.total) * 100 : 0)]);
      const lineStr = (pts) => pts.map(p => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" ");
      const areaStr = (pts) => `${padL},${(padT + plotH).toFixed(1)} ${lineStr(pts)} ${xFor(bands.length - 1).toFixed(1)},${(padT + plotH).toFixed(1)}`;

      const labels = bands.map((b, i) => {
        const x = xFor(i).toFixed(1);
        return `<text x="${x}" y="${h - 10}" text-anchor="middle" fill="var(--muted)" font-size="10" font-weight="600" style="cursor:pointer;" onclick="jumpToDeckFromAnalytics('${escapeHtmlSafe(b.subdeck)}')">${escapeHtmlSafe(b.subdeck.toUpperCase())}</text>`;
      }).join("");

      const dots = bands.map((b, i) => {
        const [x, y] = evalPts[i];
        return `<circle class="ana-radar-node" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="4.5" fill="var(--cyan)" stroke="var(--card)" stroke-width="1.5" onclick="jumpToDeckFromAnalytics('${escapeHtmlSafe(b.subdeck)}')">
          <title>${escapeHtmlSafe(b.subdeck.toUpperCase())}: ${b.percent}% avaliado (${b.known} conhecidos, ${b.gaps} gaps)</title>
        </circle>`;
      }).join("");

      return `<div class="ana-svg-stage">
        <svg viewBox="0 0 ${w} ${h}" role="img" aria-label="Curva de decaimento de domínio léxico 01K a 10K">
          ${gridLines}
          <polygon points="${areaStr(evalPts)}" fill="color-mix(in oklab, var(--cyan) 16%, transparent)"/>
          <polygon points="${areaStr(knownPts)}" fill="color-mix(in oklab, var(--color-known) 22%, transparent)"/>
          <polyline points="${lineStr(evalPts)}" fill="none" stroke="var(--cyan)" stroke-width="2" stroke-dasharray="4 3"/>
          <polyline points="${lineStr(knownPts)}" fill="none" stroke="var(--color-known)" stroke-width="2.5"/>
          ${dots}
          ${labels}
        </svg>
        <div class="ana-legend-row">
          <span class="ana-legend-item"><span class="ana-legend-dot" style="background: var(--cyan);"></span>Avaliado (%)</span>
          <span class="ana-legend-item"><span class="ana-legend-dot" style="background: var(--color-known);"></span>Conhecidos (%)</span>
        </div>
      </div>`;
    }

    let currentAnalyticsScope = "core";

    function switchAnalyticsScope(scope) {
      if (!["core", "adv", "all"].includes(scope)) return;
      currentAnalyticsScope = scope;
      document.querySelectorAll("[data-ana-scope]").forEach(btn => {
        btn.classList.toggle("active", btn.dataset.anaScope === scope);
      });
      const titleEl = document.getElementById("ana-main-chart-title");
      if (titleEl) {
        const titles = {
          core: "Curva de Domínio MWLD (Top 1.000 a 10.000)",
          adv: "Vocabulário Avançado C1–C2 (Top 11.000 a 20.000)",
          all: "Panorama Completo MWLD (Top 1.000 a 20.000)"
        };
        titleEl.textContent = titles[scope];
      }
      if (lastAnalyticsData) renderAnalyticsMainView(lastAnalyticsData);
    }

    function renderAnalyticsMainView(data) {
      const cefrBox = document.getElementById("ana-cefr-bars");
      if (!cefrBox) return;
      const core = data.cefr_bands || [];
      const adv = data.cefr_bands_advanced || [];
      const bands = currentAnalyticsScope === "adv" ? adv : currentAnalyticsScope === "all" ? [...core, ...adv] : core;
      if (!bands.length) {
        cefrBox.innerHTML = '<div style="font-size: 12px; color: var(--muted); padding: 12px;">Sem faixas disponíveis neste escopo.</div>';
        return;
      }
      if (currentAnalyticsView === "radar") {
        cefrBox.innerHTML = renderAnalyticsRadarSvg(bands);
      } else if (currentAnalyticsView === "heatmap") {
        cefrBox.innerHTML = renderAnalyticsHeatmap(bands);
      } else if (currentAnalyticsView === "curve") {
        cefrBox.innerHTML = renderAnalyticsCurveSvg(bands);
      } else {
        cefrBox.innerHTML = bands.map(renderAnalyticsBandRow).join("");
      }
    }

    function renderAnalyticsConsistencyHeatmap(heatmap, summary) {
      const box = document.getElementById("ana-consistency-heatmap");
      const pills = document.getElementById("ana-heatmap-pills");
      if (!box) return;
      const s = summary || {};
      if (pills) {
        const bestLabel = s.best_day && s.best_day.count > 0
          ? `${s.best_day.count} (${s.best_day.date.slice(8, 10)}/${s.best_day.date.slice(5, 7)})`
          : "0";
        pills.innerHTML = `
          <span class="ana-stat-pill">7 dias: <strong>${(s.last_7d_total || 0).toLocaleString('pt-BR')}</strong></span>
          <span class="ana-stat-pill">30 dias: <strong>${(s.last_30d_total || 0).toLocaleString('pt-BR')}</strong></span>
          <span class="ana-stat-pill">Dias ativos (12 sem.): <strong>${s.active_days_84d || 0}/84</strong></span>
          <span class="ana-stat-pill">Recorde diário: <strong>${bestLabel}</strong></span>
        `;
      }
      const days = Array.isArray(heatmap) ? heatmap : [];
      if (!days.length) {
        box.innerHTML = '<span style="font-size: 12px; color: var(--muted);">Sem dados diários registrados ainda.</span>';
        return;
      }
      const levelFor = (c) => c <= 0 ? 0 : c <= 15 ? 1 : c <= 50 ? 2 : c <= 120 ? 3 : 4;
      const cells = days.map(d => {
        const lvl = levelFor(d.count || 0);
        const dtFmt = `${d.date.slice(8, 10)}/${d.date.slice(5, 7)}/${d.date.slice(0, 4)}`;
        return `<div class="ana-cal-cell" data-lvl="${lvl}" title="${dtFmt}: ${d.count || 0} avaliações"></div>`;
      }).join("");
      box.innerHTML = `
        <div class="ana-cal-grid" role="img" aria-label="Mapa de calor de consistência nos últimos 84 dias">${cells}</div>
        <div class="ana-cal-legend">
          <span>Menos</span>
          <i class="ana-cal-cell" data-lvl="0"></i>
          <i class="ana-cal-cell" data-lvl="1"></i>
          <i class="ana-cal-cell" data-lvl="2"></i>
          <i class="ana-cal-cell" data-lvl="3"></i>
          <i class="ana-cal-cell" data-lvl="4"></i>
          <span>Mais</span>
        </div>
      `;
    }

    function renderAnalyticsRoiDecks(priorityDecks) {
      const box = document.getElementById("ana-roi-list");
      if (!box) return;
      const items = Array.isArray(priorityDecks) ? priorityDecks : [];
      if (!items.length) {
        box.innerHTML = '<div style="font-size: 12px; color: var(--muted);">Todas as faixas principais já foram concluídas.</div>';
        return;
      }
      box.innerHTML = items.map(it => `
        <div class="ana-roi-item">
          <div style="flex: 1; min-width: 0;">
            <div style="display: flex; justify-content: space-between; gap: 8px; font-size: 12.5px;">
              <strong>${escapeHtmlSafe(it.subdeck.toUpperCase())} · ${escapeHtmlSafe(it.label)}</strong>
              <span style="color: var(--cyan); font-weight: 600;">${it.coverage_pct}% dominado</span>
            </div>
            <div style="font-size: 11px; color: var(--muted); margin-top: 2px;">
              Faltam ${it.remaining} por triar · ${it.gaps} gaps mapeados (de ${it.total})
            </div>
            <div class="ana-roi-bar"><b style="width: ${Math.min(100, it.coverage_pct)}%;"></b></div>
          </div>
          <button type="button" class="dictation-btn primary" style="padding: 6px 12px; font-size: 11.5px;" onclick="jumpToDeckFromAnalytics('${escapeHtmlSafe(it.subdeck)}')">Focar</button>
        </div>
      `).join("");
    }

    function renderAnalyticsFunnel(funnel) {
      const box = document.getElementById("ana-funnel-box");
      if (!box || !funnel) return;
      const top = Math.max(1, funnel.evaluated || 0);
      const stages = [
        { label: "1. Acepções Triadas", val: funnel.evaluated || 0, base: top, color: "var(--blue)" },
        { label: "2. Gaps & Dúvidas Capturados", val: funnel.captured_gaps || 0, base: top, color: "var(--color-unknown)" },
        { label: "3. Frases i+1 Validadas", val: funnel.validated_i1 || 0, base: Math.max(1, funnel.captured_gaps || 1), color: "var(--amber)" },
        { label: "4. Cartões Injetados no Anki", val: funnel.injected_anki || 0, base: Math.max(1, funnel.validated_i1 || 1), color: "var(--color-known)" },
      ];
      box.innerHTML = stages.map((st, idx) => {
        const widthPct = idx === 0 ? 100 : Math.min(100, Math.max(4, Math.round((st.val / top) * 100)));
        const convPct = Math.round((st.val / st.base) * 100);
        return `
          <div class="ana-funnel-stage">
            <div class="ana-funnel-meta">
              <span style="color: var(--text); font-weight: 500;">${st.label}</span>
              <span><strong>${st.val.toLocaleString('pt-BR')}</strong> <span style="color: var(--muted); font-size: 11px;">(${idx === 0 ? '100%' : convPct + '% da etapa ant.'})</span></span>
            </div>
            <div class="ana-funnel-track">
              <div class="ana-funnel-fill" style="width: ${widthPct}%; background: ${st.color};"></div>
            </div>
          </div>
        `;
      }).join("");
    }

    function renderAnalyticsListeningPanel(ls) {
      const box = document.getElementById("ana-listening-panel");
      if (!box) return;
      const s = ls || {};
      box.innerHTML = `
        <div class="ana-listening-grid">
          <div class="ana-mini-stat">
            <small>Trechos na Fila</small>
            <strong style="color: var(--cyan);">${s.active_clips || 0}</strong>
          </div>
          <div class="ana-mini-stat">
            <small>Trechos Dominados</small>
            <strong style="color: var(--color-known);">${s.mastered_clips || 0}</strong>
          </div>
          <div class="ana-mini-stat">
            <small>Acertos 1.0x sem legenda</small>
            <strong>${s.independent_hits || 0}</strong>
          </div>
          <div class="ana-mini-stat">
            <small>Acervo Salvo</small>
            <strong>${s.mined_books || 0} obra(s) · ${s.saved_videos || 0} vídeo(s)</strong>
          </div>
        </div>
      `;
    }

    function renderAnalyticsDonut(tot) {
      const box = document.getElementById("ana-donut-panel");
      if (!box) return;
      const known = tot.known || 0;
      const gaps = tot.gaps || 0;
      const doubts = tot.doubts || 0;
      const sum = Math.max(1, known + gaps + doubts);
      const r = 44, c = 2 * Math.PI * r;
      const segK = (known / sum) * c;
      const segG = (gaps / sum) * c;
      const segD = (doubts / sum) * c;
      const pctK = Math.round((known / sum) * 100);
      const pctG = Math.round((gaps / sum) * 100);
      const pctD = Math.max(0, 100 - pctK - pctG);

      box.innerHTML = `
        <svg width="112" height="112" viewBox="0 0 112 112" role="img" aria-label="Composição da triagem">
          <circle cx="56" cy="56" r="${r}" fill="none" stroke="color-mix(in oklab, var(--text) 9%, transparent)" stroke-width="11"/>
          <circle cx="56" cy="56" r="${r}" fill="none" stroke="var(--color-known)" stroke-width="11" stroke-dasharray="${segK.toFixed(1)} ${c.toFixed(1)}" transform="rotate(-90 56 56)"/>
          <circle cx="56" cy="56" r="${r}" fill="none" stroke="var(--color-unknown)" stroke-width="11" stroke-dasharray="${segG.toFixed(1)} ${c.toFixed(1)}" stroke-dashoffset="${(-segK).toFixed(1)}" transform="rotate(-90 56 56)"/>
          <circle cx="56" cy="56" r="${r}" fill="none" stroke="var(--color-doubt)" stroke-width="11" stroke-dasharray="${segD.toFixed(1)} ${c.toFixed(1)}" stroke-dashoffset="${(-(segK + segG)).toFixed(1)}" transform="rotate(-90 56 56)"/>
          <text x="56" y="53" text-anchor="middle" fill="var(--text)" font-size="18" font-weight="800">${tot.mastery_rate || 0}%</text>
          <text x="56" y="68" text-anchor="middle" fill="var(--muted)" font-size="9" font-weight="600">DOMÍNIO</text>
        </svg>
        <div class="ana-donut-legend">
          <div class="ana-donut-row">
            <span class="ana-legend-item"><span class="ana-legend-dot" style="background: var(--color-known);"></span>Conhecidos</span>
            <strong>${known} <span style="color: var(--muted); font-weight: 500;">(${pctK}%)</span></strong>
          </div>
          <div class="ana-donut-row">
            <span class="ana-legend-item"><span class="ana-legend-dot" style="background: var(--color-unknown);"></span>Gaps (Anki)</span>
            <strong>${gaps} <span style="color: var(--muted); font-weight: 500;">(${pctG}%)</span></strong>
          </div>
          <div class="ana-donut-row">
            <span class="ana-legend-item"><span class="ana-legend-dot" style="background: var(--color-doubt);"></span>Dúvidas</span>
            <strong>${doubts} <span style="color: var(--muted); font-weight: 500;">(${pctD}%)</span></strong>
          </div>
        </div>`;
    }

    function renderAnalyticsTimeline(tl) {
      const tlBox = document.getElementById("ana-timeline-bars");
      const avgEl = document.getElementById("ana-tl-avg");
      if (!tlBox) return;
      if (!tl.length) {
        if (avgEl) avgEl.textContent = "";
        tlBox.innerHTML = '<span style="font-size: 11px; color: var(--muted);">Sem histórico datado suficiente.</span>';
        return;
      }
      const totalHits = tl.reduce((acc, x) => acc + (x.count || 0), 0);
      if (avgEl) avgEl.textContent = `· Média ${Math.round(totalHits / tl.length)}/dia`;
      const maxC = Math.max(1, ...tl.map(x => x.count));

      if (analyticsTimelineStyle === "line") {
        const w = 320, h = 76, padX = 14, padY = 10, plotH = 44;
        const pts = tl.map((item, i) => {
          const x = padX + (tl.length === 1 ? (w - 2 * padX) / 2 : (i / (tl.length - 1)) * (w - 2 * padX));
          const y = padY + plotH - ((item.count / maxC) * plotH);
          return { x, y, item };
        });
        const poly = pts.map(p => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
        const area = `${pts[0].x.toFixed(1)},${(padY + plotH).toFixed(1)} ${poly} ${pts[pts.length - 1].x.toFixed(1)},${(padY + plotH).toFixed(1)}`;
        const dots = pts.map(p => `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="3.2" fill="var(--blue)"><title>${p.item.date}: ${p.item.count} avaliações</title></circle>
          <text x="${p.x.toFixed(1)}" y="${h - 4}" text-anchor="middle" fill="var(--muted)" font-size="8.5" font-family="var(--font-mono)">${p.item.date.slice(8, 10)}/${p.item.date.slice(5, 7)}</text>`).join("");
        tlBox.innerHTML = `<svg viewBox="0 0 ${w} ${h}" style="width: 100%; height: 76px; overflow: visible;">
          <polygon points="${area}" fill="color-mix(in oklab, var(--blue) 18%, transparent)"/>
          <polyline points="${poly}" fill="none" stroke="var(--blue)" stroke-width="2"/>
          ${dots}
        </svg>`;
        return;
      }

      tlBox.innerHTML = tl.map(item => {
        const h = Math.max(10, Math.round((item.count / maxC) * 56));
        return `<div title="${item.date}: ${item.count} avaliações" style="flex: 1; display: flex; flex-direction: column; align-items: center; gap: 4px;">
          <div style="width: 100%; max-width: 18px; height: ${h}px; background: var(--blue); border-radius: 3px 3px 0 0; opacity: 0.88;"></div>
          <span style="font-size: 9px; color: var(--muted); font-family: var(--font-mono);">${item.date.slice(8, 10)}/${item.date.slice(5, 7)}</span>
        </div>`;
      }).join("");
    }

    async function loadAnalyticsModule(notifyUser = false) {
      try {
        const res = await fetch('/api/analytics');
        const data = await res.json();
        if (!data || !data.success) return;
        lastAnalyticsData = data;

        const ul = data.user_level || {};
        const tot = data.totals || {};
        const act = data.activity_summary || {};
        const ls = data.listening_stats || {};
        const cm = data.count_mode || {};
        const unitPlural = tot.unit_label || cm.unit_plural || 'unidades';

        const modeSel = document.getElementById('global-count-mode');
        if (modeSel && cm.mode) modeSel.value = cm.mode;
        const lvlSel = document.getElementById('ana-family-level-select');
        if (lvlSel && cm.family_level) lvlSel.value = String(cm.family_level);

        document.getElementById('ana-kpi-cefr').textContent = `${ul.code || 'B1'} · ${ul.label || ''}`;
        document.getElementById('ana-kpi-cefr-desc').textContent = ul.desc || '';
        document.getElementById('ana-kpi-mapped').textContent = (tot.mapped_terms || 0).toLocaleString('pt-BR');
        document.getElementById('ana-kpi-senses').textContent = `${(tot.evaluated_units ?? tot.evaluated_senses ?? 0).toLocaleString('pt-BR')} ${unitPlural} classificados`;
        document.getElementById('ana-kpi-mastery').textContent = `${tot.mastery_rate || 0}%`;
        document.getElementById('ana-kpi-breakdown').textContent = `${tot.known || 0} conhecidos · ${tot.gaps || 0} gaps · ${tot.doubts || 0} dúvidas`;
        document.getElementById('ana-kpi-jev').textContent = tot.jev_false_friends || 0;
        document.getElementById('ana-kpi-jev-sub').textContent = `${tot.jev_analyzed || 0} julgamentos em cache Jev`;

        const compEl = document.getElementById('ana-kpi-comp');
        const compSub = document.getElementById('ana-kpi-comp-sub');
        if (compEl) compEl.textContent = `${tot.estimated_text_comprehension_pct || 0}%`;
        if (compSub) compSub.textContent = `${(tot.known_unique_20k || 0).toLocaleString('pt-BR')} ${unitPlural} dominados (1k–20k)`;

        const streakEl = document.getElementById('ana-kpi-streak');
        const streakSub = document.getElementById('ana-kpi-streak-sub');
        if (streakEl) streakEl.textContent = `${act.current_streak || 0} dia(s)`;
        if (streakSub) streakSub.textContent = `Recorde: ${act.longest_streak || 0}d · ${(act.last_7d_total || 0).toLocaleString('pt-BR')} nos últimos 7d`;

        const listEl = document.getElementById('ana-kpi-listening');
        const listSub = document.getElementById('ana-kpi-listening-sub');
        if (listEl) listEl.textContent = `${ls.independent_hits || 0} acertos 1.0x`;
        if (listSub) listSub.textContent = `${ls.active_clips || 0} na fila · ${ls.mastered_clips || 0} dominado(s)`;

        const ankiEl = document.getElementById('ana-kpi-anki');
        const ankiSub = document.getElementById('ana-kpi-anki-sub');
        if (ankiEl) ankiEl.textContent = (tot.injected_cards || 0).toLocaleString('pt-BR');
        if (ankiSub) ankiSub.textContent = `${tot.ready_i1 || 0} prontos i+1 · ${tot.waiting_i1 || 0} aguardando frase`;

        renderAnalyticsConsistencyHeatmap(data.heatmap_84d || [], act);
        renderAnalyticsMainView(data);
        renderAnalyticsRoiDecks(data.priority_decks || []);
        renderAnalyticsFunnel(data.pipeline_funnel || {});
        renderAnalyticsLexicalComparison(data.lexical_comparison || []);
        renderAnalyticsListeningPanel(ls);
        renderAnalyticsDonut(tot);

        const structBox = document.getElementById('ana-struct-bars');
        if (structBox) structBox.innerHTML = (data.structures_bands || []).map(renderAnalyticsBandRow).join('');

        const posMeta = [
          ['noun', 'Substantivos', 'var(--cyan)'],
          ['verb', 'Verbos', 'var(--blue)'],
          ['adjective', 'Adjetivos', 'var(--purple)'],
          ['other', 'Outros / Listening', 'var(--amber)'],
          ['chunk', 'Chunks / PV', 'var(--color-known)'],
          ['adverb', 'Advérbios', 'var(--dim)']
        ];
        const posBox = document.getElementById('ana-pos-grid');
        if (posBox && data.pos_breakdown) {
          const totalPos = Math.max(1, Object.values(data.pos_breakdown).reduce((a, b) => a + (b || 0), 0));
          posBox.innerHTML = posMeta.map(([k, lbl, color]) => {
            const val = data.pos_breakdown[k] || 0;
            const pct = Math.round((val / totalPos) * 100);
            return `<div class="ana-pos-row">
              <div class="ana-pos-head">
                <span style="color: var(--muted);">${lbl}</span>
                <span><strong style="color: var(--text); font-family: var(--font-mono);">${val}</strong> <span style="color: var(--dim); font-size: 11px;">(${pct}%)</span></span>
              </div>
              <div class="ana-pos-track">
                <div class="ana-pos-fill" style="width: ${pct}%; background: ${color};"></div>
              </div>
            </div>`;
          }).join('');
        }

        renderAnalyticsTimeline(data.daily_timeline || []);

        if (notifyUser) showToast('Telemetria CEFR atualizada.');
      } catch (_) {
        showToast('Erro ao carregar /api/analytics.', false);
      }
    }

    async function initCountMode() {
      try {
        const res = await fetch('/api/count-mode');
        const data = await res.json();
        if (!data || !data.success) return;
        const sel = document.getElementById('global-count-mode');
        if (sel && data.mode) sel.value = data.mode;
        const lvl = document.getElementById('ana-family-level-select');
        if (lvl && data.family_level) lvl.value = String(data.family_level);
      } catch (_) {}
    }

    async function onGlobalCountModeChange(mode) {
      try {
        const res = await fetch('/api/count-mode', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ mode })
        });
        const data = await res.json();
        if (!data || !data.success) {
          showToast(data?.error || 'Erro ao alterar modo de contagem.', false);
          return;
        }
        const sel = document.getElementById('global-count-mode');
        if (sel) sel.value = data.mode;
        await Promise.all([fetchStatus(), loadWords(currentBatchOffset)]);
        if (document.getElementById('view-analytics')?.classList.contains('active') || lastAnalyticsData) {
          await loadAnalyticsModule(false);
        }
        showToast(`Contagem alterada para: ${data.meta?.label || data.mode}`);
      } catch (_) {
        showToast('Erro ao atualizar contagem lexical.', false);
      }
    }

    async function onFamilyLevelChange(level) {
      try {
        const res = await fetch('/api/count-mode', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ family_level: Number(level) })
        });
        const data = await res.json();
        if (!data || !data.success) {
          showToast(data?.error || 'Erro ao alterar nível de família.', false);
          return;
        }
        await loadWords(currentBatchOffset);
        await loadAnalyticsModule(false);
        const revBox = document.getElementById('ana-family-review-box');
        if (revBox && !revBox.hidden) await loadFamilyReview();
        showToast(`Família ajustada para Nível ${data.family_level}.`);
      } catch (_) {
        showToast('Erro ao ajustar nível de família.', false);
      }
    }

    function renderAnalyticsLexicalComparison(items) {
      const box = document.getElementById('ana-lexical-comparison');
      if (!box) return;
      const list = Array.isArray(items) ? items : [];
      if (!list.length) {
        box.innerHTML = '<div style="font-size: 12px; color: var(--muted);">Sem comparativo disponível.</div>';
        return;
      }
      const maxKnown = Math.max(1, ...list.map(x => x.known || 0));
      box.innerHTML = list.map(it => {
        const barW = Math.max(2, Math.round(((it.known || 0) / maxKnown) * 100));
        return `<button type="button" class="ana-lex-row${it.selected ? ' active' : ''}" onclick="onGlobalCountModeChange('${escapeHtmlSafe(it.mode)}')">
          <div class="ana-lex-head">
            <span><strong>${escapeHtmlSafe(it.label)}</strong> <span style="color: var(--muted); font-size: 11px;">· ${escapeHtmlSafe(it.hint)}</span></span>
            <span style="font-family: var(--font-mono); white-space: nowrap;"><strong>${(it.known || 0).toLocaleString('pt-BR')}</strong> / ${(it.total || 0).toLocaleString('pt-BR')} ${escapeHtmlSafe(it.unit_plural)} (${it.percent || 0}%)</span>
          </div>
          <div class="ana-lex-bar"><b style="width: ${barW}%;"></b></div>
        </button>`;
      }).join('');
    }

    async function toggleFamilyReviewPanel() {
      const box = document.getElementById('ana-family-review-box');
      if (!box) return;
      box.hidden = !box.hidden;
      if (!box.hidden) await loadFamilyReview();
    }

    async function loadFamilyReview() {
      const listEl = document.getElementById('ana-family-review-list');
      if (!listEl) return;
      listEl.innerHTML = '<div style="font-size: 12px; color: var(--muted);">Analisando famílias ambíguas...</div>';
      try {
        const res = await fetch('/api/family-review?limit=60');
        const data = await res.json();
        const rows = (data && data.rows) || [];
        if (!rows.length) {
          listEl.innerHTML = '<div style="font-size: 12px; color: var(--muted);">Nenhum caso ambíguo encontrado neste nível.</div>';
          return;
        }
        listEl.innerHTML = rows.map(r => {
          const action = r.split ? 'restore' : 'split';
          const btnText = r.split ? 'Reunir' : 'Separar';
          const statusTag = r.split ? ' <span style="color: var(--amber); font-size: 11px;">(separada)</span>' : '';
          return `<div class="ana-fam-row">
            <div style="min-width: 0;">
              <div><strong>${escapeHtmlSafe(r.derived)}</strong> &rarr; <code>${escapeHtmlSafe(r.base)}</code> <span style="color: var(--muted);">(${escapeHtmlSafe(r.affix)})</span>${statusTag}</div>
              <div style="font-size: 11px; color: var(--muted);">${escapeHtmlSafe((r.reasons || []).join(' · '))}</div>
            </div>
            <button type="button" class="pill-btn" onclick="toggleFamilySplit('${escapeHtmlSafe(r.derived)}', '${action}')">${btnText}</button>
          </div>`;
        }).join('');
      } catch (_) {
        listEl.innerHTML = '<div style="font-size: 12px; color: var(--color-unknown);">Erro ao carregar revisão de famílias.</div>';
      }
    }

    async function toggleFamilySplit(derived, action) {
      try {
        const res = await fetch('/api/family-override', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ derived, action })
        });
        const data = await res.json();
        if (!data || !data.success) {
          showToast('Não foi possível atualizar a família.', false);
          return;
        }
        await loadFamilyReview();
        await loadAnalyticsModule(false);
        await loadWords(currentBatchOffset);
      } catch (_) {
        showToast('Erro ao salvar ajuste de família.', false);
      }
    }


    function switchView(mode) {
      document.getElementById("view-focus").style.display = mode === "focus" ? "flex" : "none";
      document.getElementById("view-batch").style.display = mode === "batch" ? "flex" : "none";
      document.getElementById("view-gaps").style.display = mode === "gaps" ? "flex" : "none";

      const dashCard = document.querySelector(".dashboard-progress-card");
      if (dashCard) {
        dashCard.style.display = mode === "gaps" ? "none" : "block";
      }

      document.getElementById("tab-focus").classList.toggle("active", mode === "focus");
      document.getElementById("tab-batch").classList.toggle("active", mode === "batch");
      document.getElementById("tab-gaps")?.classList.toggle("active", mode === "gaps");
      document.getElementById("tab-focus").setAttribute("aria-pressed", String(mode === "focus"));
      document.getElementById("tab-batch").setAttribute("aria-pressed", String(mode === "batch"));

      if (mode === "gaps") {
        loadGapsView();
      }
    }

    // ==========================================
    // ATALHOS DE TECLADO GLOBAIS
    // ==========================================
    function setupKeyboardShortcuts() {
      window.addEventListener("keydown", (e) => {
        if (e.repeat || e.altKey || e.metaKey || e.ctrlKey) return;
        if (e.target.closest('input, select, textarea, button, a, summary, [contenteditable="true"]')) return;
        const deckPop = document.getElementById("deck-picker-popover");
        if (deckPop && deckPop.style.display !== "none") return;

        if (!document.getElementById('view-module-vocab').classList.contains('active')) return;

        const isFocusView = document.getElementById("view-focus").style.display !== "none";
        if (!isFocusView) return;

        const key = e.key.toLowerCase();
        if (key === "1" || key === "c" || e.key === "ArrowRight") {
          e.preventDefault();
          evaluateCurrent("conhecido");
        } else if (key === "2" || key === "d" || e.key === "ArrowDown") {
          e.preventDefault();
          evaluateCurrent("duvida");
        } else if (key === "3" || key === "n" || e.key === "ArrowLeft") {
          e.preventDefault();
          evaluateCurrent("desconhecido");
        } else if (key === "z" || key === "u" || key === "backspace" || (e.ctrlKey && key === "z")) {
          e.preventDefault();
          undoLastEvaluation();
        } else if (key === " " || key === "p") {
          e.preventDefault();
          skipCurrent();
        } else if (key === "k") {
          e.preventDefault();
          markBatchRemainingAsKnown();
        } else if (key === "a") {
          e.preventDefault();
          playCurrentAudio();
        } else if (key === "i") {
          e.preventDefault();
          flagIntruderWord();
        } else if (key === "e") {
          e.preventDefault();
          cycleExample();
        } else if (key === "j") {
          e.preventDefault();
          triggerJevAnalysis();
        }
      });

      // CRAFT: Enable instant :active pseudo-class button-press feedback on iOS Safari
      window.addEventListener("touchstart", () => {}, { passive: true });
    }

    function toggleMobileDefinition() {
      const card = document.getElementById("focus-card");
      const btn = document.getElementById("btn-mobile-def-toggle");
      if (!card || !btn) return;
      const expanded = card.classList.toggle("show-mobile-def");
      btn.textContent = expanded ? "Ocultar definição" : "Ver definição";
    }

    const LEXIS_THEMES = {
      obsidian: { name: 'Obsidian Mint', background: '#131719' },
      original: { name: 'Original', background: '#080b10' },
      graphite: { name: 'Grafite', background: '#111318' },
      amber: { name: 'Âmbar', background: '#141414' },
      oled: { name: 'Noite OLED', background: '#000000' },
      nord: { name: 'Nord', background: '#1b222c' },
      midnight: { name: 'Violeta', background: '#0f0e17' },
      sepia: { name: 'Sépia', background: '#f4efe6' },
      light: { name: 'Claro', background: '#f6f7f9' }
    };

    const LEXIS_FONTS = {
      inter: { name: 'Inter' },
      jakarta: { name: 'Plus Jakarta Sans' },
      atkinson: { name: 'Atkinson Hyperlegible' },
      literata: { name: 'Literata' },
      'source-serif': { name: 'Source Serif 4' },
      mono: { name: 'JetBrains Mono' }
    };

    function applyLexisTheme(theme, persist = true, pairedFont = null) {
      const candidate = theme === 'paper' ? 'light' : theme;
      const normalized = Object.hasOwn(LEXIS_THEMES, candidate) ? candidate : 'obsidian';
      document.documentElement.setAttribute('data-theme', normalized);
      let saved = true;
      if (persist) {
        try { localStorage.setItem('lexis_theme', normalized); } catch (_) { saved = false; }
      }
      if (pairedFont) {
        applyLexisFont(pairedFont, persist);
      }
      document.querySelectorAll('[data-theme-option]').forEach(button => {
        button.setAttribute('aria-pressed', String(button.dataset.themeOption === normalized));
      });
      const meta = document.querySelector('meta[name="theme-color"]');
      if (meta) meta.setAttribute('content', LEXIS_THEMES[normalized].background);
      const status = document.getElementById('theme-save-status');
      if (status) status.textContent = persist
        ? (saved ? `Tema ${LEXIS_THEMES[normalized].name}${pairedFont ? ' + fonte ' + LEXIS_FONTS[pairedFont].name : ''} salvo.` : 'Tema aplicado. Não foi possível salvar neste navegador.')
        : '';
    }

    function applyLexisFont(font, persist = true) {
      const normalized = Object.hasOwn(LEXIS_FONTS, font) ? font : 'inter';
      document.documentElement.setAttribute('data-font', normalized);
      let saved = true;
      if (persist) {
        try { localStorage.setItem('lexis_font', normalized); } catch (_) { saved = false; }
      }
      document.querySelectorAll('[data-font-option]').forEach(button => {
        button.setAttribute('aria-pressed', String(button.dataset.fontOption === normalized));
      });
      const status = document.getElementById('theme-save-status');
      if (status && persist) {
        status.textContent = saved
          ? `Fonte ${LEXIS_FONTS[normalized].name} salva.`
          : 'Fonte aplicada. Não foi possível salvar neste navegador.';
      }
    }

    function openAppearanceSettings() {
      document.getElementById('appearance-settings').showModal();
    }

    function toggleLexisTheme() { openAppearanceSettings(); }

    function updateListeningQueueBadge(activeCount) {
      const badge = document.getElementById('listening-queue-badge');
      if (!badge) return;
      const count = Number(activeCount) || 0;
      badge.textContent = String(count);
      badge.hidden = count === 0;
    }

    async function loadListeningQueue() {
      try {
        const res = await fetch('/api/listening-queue', { cache: 'no-store' });
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const data = await res.json();
        listeningQueueItems = Array.isArray(data.items) ? data.items : [];
        updateListeningQueueBadge(data.activeCount);
        renderListeningQueue();
      } catch (_) {
        const summary = document.getElementById('listening-queue-summary');
        if (summary) summary.textContent = 'Não foi possível carregar a Fila de Treino Auditivo.';
      }
    }

    function setListeningQueueFilter(filter) {
      if (!['active', 'mastered'].includes(filter)) return;
      listeningQueueFilter = filter;
      const btnA = document.getElementById('btn-queue-filter-active');
      const btnM = document.getElementById('btn-queue-filter-mastered');
      if (btnA) { btnA.classList.toggle('primary', filter === 'active'); btnA.setAttribute('aria-pressed', String(filter === 'active')); }
      if (btnM) { btnM.classList.toggle('primary', filter === 'mastered'); btnM.setAttribute('aria-pressed', String(filter === 'mastered')); }
      renderListeningQueue();
    }

    function escapeListeningHtml(str) {
      return String(str || '').replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
    }

    function renderListeningQueue() {
      const listEl = document.getElementById('listening-queue-list');
      const summaryEl = document.getElementById('listening-queue-summary');
      if (!listEl || !summaryEl) return;
      const activeItems = listeningQueueItems.filter(it => (it.status || 'active') === 'active');
      const masteredItems = listeningQueueItems.filter(it => it.status === 'mastered');
      const visible = listeningQueueFilter === 'mastered' ? masteredItems : activeItems;
      summaryEl.textContent = `${activeItems.length} na fila · ${masteredItems.length} dominado(s) · domínio manual`;
      if (!visible.length) {
        listEl.innerHTML = `<div class="listening-queue-item" style="color: var(--muted); font-size: 13.5px;">${
          listeningQueueFilter === 'mastered'
            ? 'Nenhum trecho marcado como Dominado ainda.'
            : 'Sua fila de treino auditivo está vazia. Ao ouvir um trecho difícil em Vídeo ou Escuta às Cegas, clique em “Não entendi · Salvar na Fila”.'
        }</div>`;
        return;
      }
      const sourceLabels = { youtube: 'YouTube', 'local-video': 'Vídeo local', 'local-audio': 'Áudio local' };
      listEl.innerHTML = visible.map(it => {
        const srcLabel = sourceLabels[it.sourceType] || 'Mídia';
        const timeRange = `${formatTime(it.start)} – ${formatTime(it.end)}`;
        const hits = Number(it.independentHits) || 0;
        const attempts = Number(it.attempts) || 1;
        const hitsBadge = hits > 0 ? `<span class="listening-queue-hits">${hits}x sem legenda (1.0x)</span>` : '';
        const isMastered = it.status === 'mastered';
        const toggleBtn = isMastered
          ? `<button type="button" class="dictation-btn" onclick="setListeningQueueItemStatus('${escapeListeningHtml(it.id)}', 'active')">Voltar para fila</button>`
          : `<button type="button" class="dictation-btn btn-rec-understood" style="min-height: 34px; padding: 4px 12px;" onclick="setListeningQueueItemStatus('${escapeListeningHtml(it.id)}', 'mastered')">Dominado</button>`;
        const hitBtn = isMastered
          ? ''
          : `<button type="button" class="dictation-btn" onclick="logQueueItemHit('${escapeListeningHtml(it.id)}')">Entendi (1.0x)</button>`;
        return `
          <article class="listening-queue-item" data-queue-id="${escapeListeningHtml(it.id)}">
            <div class="listening-queue-meta">
              <span class="listening-queue-source">${srcLabel}</span>
              <strong style="color: var(--text);">${escapeListeningHtml(it.sourceTitle || it.sourceId)}</strong>
              <span style="font-family: var(--font-mono); color: var(--cyan);">${timeRange}</span>
              <span>${attempts} rodada(s)</span>
              ${hitsBadge}
            </div>
            <details class="listening-queue-transcript">
              <summary>Ver transcrição (use só depois de ouvir)</summary>
              <p><strong>${escapeListeningHtml(it.en || '(Sem transcrição vinculada)')}</strong></p>
              ${it.pt ? `<p style="color: var(--muted); font-size: 12.5px;">${escapeListeningHtml(it.pt)}</p>` : ''}
            </details>
            <div class="listening-queue-actions">
              <button type="button" class="dictation-btn primary" onclick="practiceListeningQueueItem('${escapeListeningHtml(it.id)}')">Praticar trecho</button>
              ${hitBtn}
              ${toggleBtn}
              <button type="button" class="dictation-btn" onclick="deleteListeningQueueItem('${escapeListeningHtml(it.id)}')" style="margin-left: auto; color: var(--muted);">Remover</button>
            </div>
          </article>
        `;
      }).join('');
    }

    function currentVideoClipPayload() {
      const seg = currentSegment();
      if (!seg) return null;
      const timing = currentSegmentTiming() || seg;
      const isLocal = Boolean(VideoController && VideoController.isLocal);
      return {
        sourceType: isLocal ? 'local-video' : 'youtube',
        sourceId: isLocal ? (activeVideoData.identity || activeVideoData.title || 'local-video') : (activeVideoData.videoId || activeVideoData.title || 'youtube'),
        sourceTitle: activeVideoData.title || activeVideoData.videoId || 'Vídeo',
        start: timing.start,
        end: timing.end,
        en: seg.en || '',
        pt: seg.pt || '',
        assisted: Boolean(segmentAssisted),
      };
    }

    async function markListeningUnderstood() {
      const seg = currentSegment();
      if (!seg) return;
      if (activeQueueItemId) {
        try {
          await fetch('/api/listening-queue/attempt', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              id: activeQueueItemId,
              understood: true,
              assisted: Boolean(segmentAssisted),
              speed: currentDictationSpeed || 1.0,
            }),
          });
          loadListeningQueue();
        } catch (_) {}
      }
      const msg = (!segmentAssisted && (currentDictationSpeed || 1.0) >= 1.0)
        ? 'Reconhecido em velocidade normal sem legenda.'
        : 'Trecho concluído com apoio. Repita depois sem legenda em 1.0x.';
      showToast(msg);
      activeQueueItemId = null;
      if (currentSegmentIndex < activeVideoData.segments.length - 1) {
        loadSegment(currentSegmentIndex + 1, true);
      } else {
        VideoController.pause();
        stopVideoWatcher();
        showToast('Fim dos trechos deste vídeo.');
      }
    }

    async function markListeningNotUnderstood() {
      const payload = currentVideoClipPayload();
      if (!payload) return showToast('Selecione um trecho com legenda ou tempo definido.', false);
      try {
        const res = await fetch('/api/listening-queue/upsert', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        });
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const data = await res.json();
        if (!data.success) throw new Error(data.error || 'Falha ao salvar na fila.');
        activeQueueItemId = data.item && data.item.id ? data.item.id : null;
        updateListeningQueueBadge(data.activeCount);
        showToast('Salvo na Fila de Treino Auditivo (sem alterar seu Vocabulário). Repita, reduza a velocidade ou veja a transcrição.');
      } catch (err) {
        showToast('Não foi possível salvar na Fila de Treino Auditivo.', false);
      }
    }

    function toggleRecognitionTranscript() {
      const seg = currentSegment();
      const box = document.getElementById('listening-rec-transcript');
      const btn = document.getElementById('btn-rec-reveal');
      if (!seg || !box || !btn) return;
      const willShow = box.hidden;
      box.hidden = !willShow;
      btn.textContent = willShow ? 'Ocultar transcrição' : 'Mostrar transcrição';
      if (willShow) {
        segmentAssisted = true;
        document.getElementById('rec-transcript-en').textContent = seg.en || '(Sem texto)';
        document.getElementById('rec-transcript-pt').textContent = seg.pt || '';
        const chipsEl = document.getElementById('rec-word-chips');
        if (chipsEl) {
          const words = Array.from(new Set(
            String(seg.en || '').replace(/[^a-zA-Z'-]+/g, ' ').trim().split(/\s+/).filter(w => w.length >= 2)
          ));
          chipsEl.innerHTML = words.map(w =>
            `<button type="button" class="rec-word-chip" onclick="sendSingleWordToVocab('${escapeListeningHtml(w)}')">+ ${escapeListeningHtml(w)}</button>`
          ).join('');
        }
      }
    }

    async function sendSingleWordToVocab(word) {
      const clean = String(word || '').trim();
      if (!clean) return;
      const seg = currentSegment();
      try {
        const res = await fetch('/api/evaluate', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            id: 'listening_word_' + listeningHash(clean.toLowerCase()),
            word: clean,
            pos: 'WORD',
            subdeck: 'listening-vocab',
            definition_en: seg && seg.en ? 'Contexto de Listening: ' + seg.en : clean,
            definition_pt: seg && seg.pt ? seg.pt : '',
            example_1: seg && seg.en ? seg.en : clean,
            card_id: null,
            status: 'desconhecido',
          }),
        });
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const data = await res.json();
        if (!data.success) throw new Error(data.error || 'Erro ao enviar palavra.');
        showToast(`Palavra “${clean}” enviada explicitamente para Vocabulário.`);
        fetchStatus();
      } catch (_) {
        showToast(`Não foi possível enviar “${clean}” para Vocabulário.`, false);
      }
    }

    function markBlindAudioUnderstood() {
      showToast('Trecho reconhecido em Escuta às Cegas.');
      if (audioTracks && audioTracks.length > 1) stepListeningTrack(1);
    }

    let savedLibraryVideos = [];
    let savedLibraryAudios = [];
    let activeSavedAudioId = null;
    let activeSavedAudioTitle = '';
    let activeSavedLocalVideoId = null;
    let activeLibraryTab = 'catalog';

    async function markBlindAudioNotUnderstood() {
      const audio = listeningAudio();
      const track = (audioTracks && audioTracks[audioTrackIndex]) || null;
      const curTime = audio && Number.isFinite(audio.currentTime) ? audio.currentTime : 0;
      const payload = {
        sourceType: 'local-audio',
        sourceId: activeSavedAudioId || document.getElementById('listening-track-label')?.textContent || 'local-audio',
        sourceTitle: activeSavedAudioTitle || document.getElementById('listening-player-title')?.textContent || 'Áudio local',
        start: track ? track.start : Math.max(0, curTime - 4),
        end: track ? track.end : curTime + 2,
        en: track ? (track.en || '') : '',
        pt: track ? (track.pt || '') : '',
        assisted: false,
      };
      try {
        const res = await fetch('/api/listening-queue/upsert', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        });
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const data = await res.json();
        if (!data.success) throw new Error(data.error || 'Erro ao salvar.');
        updateListeningQueueBadge(data.activeCount);
        showToast('Trecho de áudio salvo na Fila de Treino Auditivo.');
      } catch (_) {
        showToast('Não foi possível salvar este trecho de áudio na Fila.', false);
      }
    }

    function practiceListeningQueueItem(id) {
      const item = listeningQueueItems.find(it => it.id === id);
      if (!item) return;
      if (item.sourceType === 'youtube' && item.sourceId) {
        activeQueueItemId = item.id;
        pauseListeningMedia();
        selectedYoutubeData = {
          videoId: item.sourceId,
          title: item.sourceTitle || item.sourceId,
          segments: [{ start: item.start, end: item.end, en: item.en || '', pt: item.pt || '' }],
        };
        switchListeningSubmode('video');
        switchVideoExerciseMode('recognition');
        if (VideoController.isLocal) switchVideoSource('youtube');
        else { activeVideoData = selectedYoutubeData; activateDictationData(); }
        if (ytReady && ytPlayer && typeof ytPlayer.cueVideoById === 'function') {
          ytPlayer.cueVideoById(item.sourceId, item.start);
          loadSegment(0, true, false);
        } else {
          initYouTubePlayer();
        }
        return;
      }
      const savedMedia = savedLibraryAudios.find(m => m.id === item.sourceId);
      if (savedMedia && savedMedia.url) {
        activeQueueItemId = item.id;
        pauseListeningMedia();
        if (savedMedia.kind === 'video' || item.sourceType === 'local-video') {
          activeSavedLocalVideoId = savedMedia.id;
          localVideoData = {
            title: savedMedia.title,
            identity: savedMedia.id,
            url: savedMedia.url,
            isLocal: true,
            segments: [{ start: item.start, end: item.end, en: item.en || '', pt: item.pt || '' }],
          };
          const video = document.getElementById('local-video-player');
          video.src = savedMedia.url;
          video.onplay = startVideoWatcher;
          video.onpause = stopVideoWatcher;
          video.onended = stopVideoWatcher;
          switchListeningSubmode('video');
          switchVideoExerciseMode('recognition');
          switchVideoSource('local');
          video.onloadedmetadata = () => { loadSegment(0, true, false); };
          video.load();
          return;
        }
        activeSavedAudioId = savedMedia.id;
        activeSavedAudioTitle = savedMedia.title;
        audioObjectURL = savedMedia.url;
        audioTracks = [{ start: item.start, end: item.end, en: item.en || '', pt: item.pt || '' }];
        audioTrackIndex = 0;
        switchListeningSubmode('audio');
        const audio = listeningAudio();
        audio.src = savedMedia.url;
        audio.onloadedmetadata = () => {
          selectListeningTrack(0);
          startListeningAudio();
        };
        audio.load();
        return;
      }
      showToast('Este trecho veio de um arquivo local antigo não salvo. Envie o arquivo na Biblioteca para salvá-lo permanentemente.', false);
    }

    async function logQueueItemHit(id) {
      try {
        const res = await fetch('/api/listening-queue/attempt', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ id, understood: true, assisted: false, speed: 1.0 }),
        });
        if (!res.ok) throw new Error('HTTP ' + res.status);
        showToast('Acerto sem legenda em 1.0x registrado. Marque Dominado quando sentir confiança.');
        loadListeningQueue();
      } catch (_) {
        showToast('Não foi possível registrar a rodada.', false);
      }
    }

    async function setListeningQueueItemStatus(id, status) {
      try {
        const res = await fetch('/api/listening-queue/status', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ id, status }),
        });
        if (!res.ok) throw new Error('HTTP ' + res.status);
        showToast(status === 'mastered' ? 'Trecho marcado como Dominado.' : 'Trecho devolvido para a Fila de Treino.');
        loadListeningQueue();
      } catch (_) {
        showToast('Não foi possível atualizar o status do trecho.', false);
      }
    }

    async function deleteListeningQueueItem(id) {
      try {
        const res = await fetch('/api/listening-queue/status', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ id, action: 'delete' }),
        });
        if (!res.ok) throw new Error('HTTP ' + res.status);
        showToast('Trecho removido da Fila de Treino.');
        loadListeningQueue();
      } catch (_) {
        showToast('Não foi possível remover o trecho.', false);
      }
    }

    function switchLibraryTab(tab, persist = true) {
      if (!['catalog', 'books', 'videos', 'audio'].includes(tab)) return;
      activeLibraryTab = tab;
      if (persist) {
        try { localStorage.setItem('lexis_library_tab', tab); } catch (_) {}
      }
      const tabs = ['catalog', 'books', 'videos', 'audio'];
      for (const t of tabs) {
        const panel = document.getElementById('lib-panel-' + t);
        if (panel) panel.hidden = t !== tab;
        const btn = document.getElementById('btn-lib-tab-' + t);
        if (btn) {
          btn.classList.toggle('active', t === tab);
          btn.setAttribute('aria-selected', String(t === tab));
        }
      }
      const descs = {
        catalog: 'Acesse seus materiais salvos em 1 clique ou use as abas acima para importar livros, vídeos e áudios.',
        books: 'Envie um livro (.epub), legenda (.srt/.vtt) ou cole um texto para gerar um deck com meta de 95% de cobertura.',
        videos: 'Salve links do YouTube permanentemente na Biblioteca ou envie um vídeo local (.mp4 + .srt) para praticar no Listening.',
        audio: 'Envie um arquivo de áudio local e legenda opcional — ficam salvos na Biblioteca para ouvir no PC e no celular.'
      };
      const descEl = document.getElementById('library-tab-desc');
      if (descEl) descEl.textContent = descs[tab];
      if (tab === 'catalog') {
        loadMediaDecksList();
        loadLibraryVideos();
        loadLibraryAudios();
      } else if (tab === 'videos') {
        loadLibraryVideos();
      } else if (tab === 'audio') {
        loadLibraryAudios();
      }
    }

    async function loadLibraryVideos() {
      try {
        const res = await fetch('/api/library/videos', { cache: 'no-store' });
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const data = await res.json();
        savedLibraryVideos = Array.isArray(data.items) ? data.items : [];
        renderLibraryVideos();
      } catch (_) {}
    }

    function renderLibraryVideos() {
      const countEl = document.getElementById('library-videos-count');
      if (countEl) {
        countEl.textContent = `${savedLibraryVideos.length} ${savedLibraryVideos.length === 1 ? 'vídeo' : 'vídeos'}`;
      }
      const emptyHtml = '<div style="font-size: 12px; color: var(--muted); padding: 14px; border: 1px dashed var(--line); border-radius: 10px; text-align: center;">Nenhum vídeo salvo ainda. Adicione um link do YouTube na aba Vídeos para abrir em 1 clique no Listening.</div>';
      const cardsHtml = savedLibraryVideos.length
        ? savedLibraryVideos.map(v => {
            const segCount = Array.isArray(v.segments) && v.segments.length ? ` · ${v.segments.length} trechos SRT` : '';
            return `
              <article class="library-video-card" data-video-id="${escapeListeningHtml(v.videoId)}">
                <div class="library-video-meta">
                  <span class="listening-queue-source">YouTube</span>
                  <strong style="color: var(--text);">${escapeListeningHtml(v.title)}</strong>
                  <span style="font-family: var(--font-mono); font-size: 11px;">${escapeListeningHtml(v.videoId)}${segCount}</span>
                </div>
                <div class="library-video-actions">
                  <button type="button" class="dictation-btn primary" onclick="openSavedLibraryVideo('${escapeListeningHtml(v.videoId)}')">Praticar Listening</button>
                  <button type="button" class="dictation-btn" onclick="deleteSavedLibraryVideo('${escapeListeningHtml(v.videoId)}')" style="margin-left: auto; color: var(--muted);">Remover</button>
                </div>
              </article>
            `;
          }).join('')
        : emptyHtml;
      const catEl = document.getElementById('library-videos-catalog');
      if (catEl) catEl.innerHTML = cardsHtml;
    }

    async function saveAndLoadYoutubeVideo() {
      const urlInput = document.getElementById('yt-url-input');
      const titleInput = document.getElementById('yt-title-input');
      const rawUrl = (urlInput ? urlInput.value : '').trim();
      const rawTitle = (titleInput ? titleInput.value : '').trim();
      if (!rawUrl) return showToast('Cole um link ou ID do YouTube primeiro.', false);
      try {
        const res = await fetch('/api/library/videos/save', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ url: rawUrl, title: rawTitle }),
        });
        const data = await res.json();
        if (!res.ok || !data.success) throw new Error(data.error || 'Link do YouTube inválido.');
        savedLibraryVideos = Array.isArray(data.items) ? data.items : savedLibraryVideos;
        renderLibraryVideos();
        if (titleInput) titleInput.value = '';
        const item = data.item;
        pauseListeningMedia();
        const savedSegs = Array.isArray(item.segments) ? item.segments : [];
        selectedYoutubeData = { videoId: item.videoId, title: item.title, segments: savedSegs };
        if (VideoController.isLocal) switchVideoSource('youtube');
        else { activeVideoData = selectedYoutubeData; activateDictationData(); }
        if (ytReady && ytPlayer && typeof ytPlayer.cueVideoById === 'function') ytPlayer.cueVideoById(item.videoId);
        else initYouTubePlayer();
        if (!savedSegs.length) fetchYoutubeTranscript(item.videoId);
        switchLibraryTab('catalog');
        showToast(`Vídeo “${item.title}” salvo em Meus Materiais.`);
      } catch (err) {
        showToast(err && err.message ? err.message : 'Não foi possível salvar o vídeo.', false);
      }
    }

    function openSavedLibraryVideo(videoId) {
      if (!videoId) return;
      const saved = savedLibraryVideos.find(v => v.videoId === videoId);
      const title = (saved && saved.title) || videoId;
      const savedSegs = saved && Array.isArray(saved.segments) ? structuredClone(saved.segments) : [];
      pauseListeningMedia();
      selectedYoutubeData = { videoId, title, segments: savedSegs };
      switchStudyMode('listening', 'video');
      switchVideoExerciseMode('recognition');
      if (VideoController.isLocal) switchVideoSource('youtube');
      else { activeVideoData = selectedYoutubeData; activateDictationData(); }
      if (ytReady && ytPlayer && typeof ytPlayer.cueVideoById === 'function') ytPlayer.cueVideoById(videoId);
      else initYouTubePlayer();
      if (!savedSegs.length) fetchYoutubeTranscript(videoId);
      showToast(`Abrindo “${title}” no Listening...`);
    }

    async function deleteSavedLibraryVideo(videoId) {
      try {
        const res = await fetch('/api/library/videos/delete', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ videoId }),
        });
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const data = await res.json();
        savedLibraryVideos = Array.isArray(data.items) ? data.items : [];
        renderLibraryVideos();
        showToast('Vídeo removido da Biblioteca.');
      } catch (_) {
        showToast('Não foi possível remover o vídeo.', false);
      }
    }

    async function loadLibraryAudios() {
      try {
        const res = await fetch('/api/library/audios', { cache: 'no-store' });
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const data = await res.json();
        savedLibraryAudios = Array.isArray(data.items) ? data.items : [];
        renderLibraryAudios();
      } catch (_) {}
    }

    function renderLibraryAudios() {
      const countEl = document.getElementById('library-audios-count');
      if (countEl) {
        countEl.textContent = `${savedLibraryAudios.length} ${savedLibraryAudios.length === 1 ? 'arquivo' : 'arquivos'}`;
      }
      const catEl = document.getElementById('library-audios-catalog');
      if (!catEl) return;
      if (!savedLibraryAudios.length) {
        catEl.innerHTML = '<div style="font-size: 12px; color: var(--muted); padding: 14px; border: 1px dashed var(--line); border-radius: 10px; text-align: center;">Nenhum áudio ou vídeo local salvo ainda. Envie pelas abas Áudios ou Vídeos para ouvir no PC e no celular.</div>';
        return;
      }
      catEl.innerHTML = savedLibraryAudios.map(a => {
        const isVid = a.kind === 'video';
        const badge = isVid ? 'Vídeo Local' : 'Áudio Local';
        const mb = ((a.sizeBytes || 0) / (1024 * 1024)).toFixed(1);
        const segTxt = Array.isArray(a.segments) && a.segments.length ? ` · ${a.segments.length} trechos` : '';
        return `
          <article class="library-video-card" data-audio-id="${escapeListeningHtml(a.id)}">
            <div class="library-video-meta">
              <span class="listening-queue-source">${badge}</span>
              <strong style="color: var(--text);">${escapeListeningHtml(a.title)}</strong>
              <span>${mb} MB${segTxt}</span>
            </div>
            <div class="library-video-actions">
              <button type="button" class="dictation-btn primary" onclick="openSavedLibraryAudio('${escapeListeningHtml(a.id)}')">Praticar Listening</button>
              <button type="button" class="dictation-btn" onclick="deleteSavedLibraryAudio('${escapeListeningHtml(a.id)}')" style="margin-left: auto; color: var(--muted);">Remover</button>
            </div>
          </article>
        `;
      }).join('');
    }

    function openSavedLibraryAudio(id) {
      const item = savedLibraryAudios.find(a => a.id === id);
      if (!item || !item.url) return;
      pauseListeningMedia();
      const segs = Array.isArray(item.segments) ? structuredClone(item.segments) : [];
      if (item.kind === 'video') {
        activeSavedLocalVideoId = item.id;
        localVideoData = { title: item.title, identity: item.id, url: item.url, isLocal: true, segments: segs };
        const video = document.getElementById('local-video-player');
        video.src = item.url;
        video.onplay = startVideoWatcher;
        video.onpause = stopVideoWatcher;
        video.onended = stopVideoWatcher;
        switchStudyMode('listening', 'video');
        switchVideoExerciseMode('recognition');
        switchVideoSource('local');
        video.load();
        showToast(`Abrindo vídeo local “${item.title}” no Listening...`);
        return;
      }
      activeSavedAudioId = item.id;
      activeSavedAudioTitle = item.title;
      audioObjectURL = item.url;
      audioTracks = segs;
      audioTrackIndex = 0;
      switchStudyMode('listening', 'audio');
      const audio = listeningAudio();
      audio.src = item.url;
      document.getElementById('listening-player-title').textContent = item.title;
      audio.onloadedmetadata = () => {
        if (audioTracks.length) selectListeningTrack(0);
        updateListeningTime();
      };
      audio.load();
      hideListeningTranscript();
      showToast(`Abrindo áudio “${item.title}” em Escuta às Cegas...`);
    }

    async function deleteSavedLibraryAudio(id) {
      try {
        const res = await fetch('/api/library/audios/delete', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ id }),
        });
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const data = await res.json();
        savedLibraryAudios = Array.isArray(data.items) ? data.items : [];
        renderLibraryAudios();
        showToast('Arquivo removido da Biblioteca.');
      } catch (_) {
        showToast('Não foi possível remover o arquivo.', false);
      }
    }

    function switchAnkiHubSubtab(sub) {
      if (!['overview', 'curate'].includes(sub)) return;
      const ovPane = document.getElementById('anki-overview-pane');
      const curPane = document.getElementById('view-gaps');
      const btnOv = document.getElementById('btn-anki-sub-overview');
      const btnCur = document.getElementById('btn-anki-sub-curate');
      if (ovPane) ovPane.style.display = sub === 'overview' ? 'block' : 'none';
      if (curPane) curPane.style.display = sub === 'curate' ? 'flex' : 'none';
      if (btnOv) { btnOv.classList.toggle('active', sub === 'overview'); btnOv.setAttribute('aria-selected', String(sub === 'overview')); }
      if (btnCur) { btnCur.classList.toggle('active', sub === 'curate'); btnCur.setAttribute('aria-selected', String(sub === 'curate')); }
      if (sub === 'curate') loadGapsView();
      else loadAnkiHubModule(false);
    }

    function exportFullLexisBackup() {
      window.location.href = '/api/backup/export';
      showToast('Gerando download do backup completo (Vocabulário + Listening + Biblioteca)...');
    }

    async function importFullLexisBackup(event) {
      const file = event.target.files && event.target.files[0];
      if (!file) return;
      try {
        const parsed = JSON.parse(await file.text());
        const res = await fetch('/api/backup/import', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(parsed),
        });
        const data = await res.json();
        if (!res.ok || !data.success) throw new Error(data.error || 'Falha ao importar backup.');
        showToast(data.message || 'Backup completo restaurado com sucesso!');
        fetchStatus();
        loadAnkiHubModule(false);
        loadListeningQueue();
        loadLibraryVideos();
        loadLibraryAudios();
        loadMediaDecksList(true);
      } catch (err) {
        showToast(err && err.message ? err.message : 'Arquivo de backup inválido.', false);
      } finally {
        event.target.value = '';
      }
    }

    (function initLexisTheme() {
      let saved = 'original';
      try { saved = localStorage.getItem('lexis_theme') || saved; } catch (_) {}
      applyLexisTheme(saved, false);
      let savedFont = 'inter';
      try { savedFont = localStorage.getItem('lexis_font') || savedFont; } catch (_) {}
      applyLexisFont(savedFont, false);
      let exMode = 'recognition';
      try { exMode = localStorage.getItem('lexis_video_exercise_mode') || exMode; } catch (_) {}
      switchVideoExerciseMode(exMode, false);
      let libTab = 'catalog';
      try { libTab = localStorage.getItem('lexis_library_tab') || libTab; } catch (_) {}
      switchLibraryTab(libTab, false);
      loadListeningQueue();
      loadLibraryVideos();
      loadLibraryAudios();
    })();

    (function initLocalLiveReload() {
      const host = window.location.hostname;
      if (host !== "127.0.0.1" && host !== "localhost") return;
      let prev = null;
      setInterval(async () => {
        try {
          const r = await fetch("/api/dev-watch", { cache: "no-store" });
          if (!r.ok) return;
          const cur = await r.json();
          if (!prev) { prev = cur; return; }
          if (cur.html !== prev.html || cur.js !== prev.js) {
            window.location.reload();
            return;
          }
          if (cur.css !== prev.css) {
            const link = document.querySelector('link[href*="/static/css/lexis.css"]');
            if (link) {
              link.href = `/static/css/lexis.css?t=${cur.css}`;
            }
          }
          prev = cur;
        } catch (_) {}
      }, 700);
    })();

  