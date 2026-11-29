(() => {
  'use strict';

  const byId = id => document.getElementById(id);
  const dialog = byId('researchDialog');
  const msaForm = byId('msaResearchForm'), pairForm = byId('pairResearchForm');
  const msaDataset = byId('msaDataset'), msaMethod = byId('msaMethod'), msaSelection = byId('msaSelection');
  const pairDataset = byId('pairDataset'), pairReference = byId('pairReference'), pairMobile = byId('pairMobile');
  const pairMsa = byId('pairMsa'), notice = byId('researchStatus');
  const token = value => typeof value === 'string' && /^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$/.test(value);
  const accession = value => typeof value === 'string' && /^[A-Z0-9]{6,10}$/.test(value);
  const text = value => typeof value === 'string' && value.length > 0 && value.length <= 160;

  function validate(data) {
    const {datasets, structures} = data;
    if (!Array.isArray(datasets) || !datasets.length || !Array.isArray(structures) || datasets.length > 30 || structures.length > 100 ||
        !datasets.every(set => set && token(set.id) && text(set.label) && token(set.profile) && Array.isArray(set.entries) &&
          set.entries.length && set.entries.length <= 30 && set.entries.every(entry => entry && accession(entry.accession) &&
            text(entry.label ?? entry.organism ?? entry.accession))) ||
        !structures.every(item => item && /^[0-9][A-Z0-9]{3}:[A-Za-z0-9]$/.test(item.id) && text(item.label) &&
          datasets.some(set => set.id === item.dataset && set.entries.some(entry => entry.accession === item.accession)))) {
      throw new Error('Invalid research catalog');
    }
    return data;
  }

  function options(select, items, placeholder) {
    const previous = select.value;
    const choices = items.map(([id, label]) => new Option(label, id));
    if (placeholder != null) choices.unshift(new Option(placeholder, ''));
    select.replaceChildren(...choices);
    if (choices.some(option => option.value === previous)) select.value = previous;
  }

  window.createResearchControls = ({translate, authExpired, submit}) => {
    let enabled = false, catalog = null, loading = false, error = false;
    let mode = 'msa', alignments = [], opener = null, handoffId = '';

    function label(item, fallback) {
      const english = item.label_en ?? item.label ?? item.organism ?? fallback;
      const chinese = item.label_zh;
      return typeof chinese === 'string' ? translate(english, chinese) : english;
    }

    function checkSelections() {
      msaForm.querySelector('button[type=submit]').disabled = !msaDataset.value || !msaSelection.value;
      pairForm.querySelector('button[type=submit]').disabled = !pairReference.value || !pairMobile.value ||
        pairReference.value === pairMobile.value || (!!handoffId && pairMsa.value !== handoffId);
    }

    function refreshMsa() {
      const set = catalog.datasets.find(item => item.id === msaDataset.value);
      const isProfile = msaMethod.value === 'hmmer';
      byId('msaSelectionLabel').textContent = isProfile
        ? translate('Family profile', '蛋白家族模型') : translate('Reference sequence', '参考序列');
      options(msaSelection, !set ? [] : isProfile
        ? [[set.profile, (set.profile_label ?? set.profile)]]
        : set.entries.map(entry => [entry.accession, `${entry.accession} · ${label(entry, entry.accession)}`]));
      checkSelections();
    }

    function refreshPair() {
      const handoff = alignments.find(item => item.id === handoffId);
      const structures = catalog.structures.filter(item => item.dataset === pairDataset.value &&
        (!handoffId || handoff?.rows.some(row => row.accession === item.accession)));
      const prompt = translate('Choose a structure', '请选择结构');
      const list = items => items.map(item => [item.id, `${item.id} · ${label(item, item.id)}`]);
      options(pairReference, list(structures), prompt);
      options(pairMobile, list(structures.filter(item => item.id !== pairReference.value)), prompt);
      const reference = structures.find(item => item.id === pairReference.value);
      const mobile = structures.find(item => item.id === pairMobile.value);
      const compatible = handoffId ? alignments.filter(msa => msa.id === handoffId) :
        alignments.filter(msa => msa.dataset === pairDataset.value &&
        msa.rows.some(row => row.accession === reference?.accession) && msa.rows.some(row => row.accession === mobile?.accession));
      options(pairMsa, compatible.map(msa => [msa.id,
        `${msa.method === 'hmmer' ? 'HMMER' : 'MMseqs2'} · ${msa.selection} · ${msa.id.slice(0, 8)}`]),
        handoffId ? null : translate('Choose or generate MSA automatically', '自动选择或生成 MSA'));
      pairMsa.disabled = !!handoffId;
      const note = byId('pairMsaNote');
      if (handoffId) {
        note.textContent = structures.length > 1 ? '' :
          translate('This alignment needs two compatible structures in the catalog.', '此 MSA 在当前目录中缺少两份可配对的结构。');
      } else {
        note.textContent = pairMsa.value ? '' : translate(
          'A compatible MSA from this conversation will be reused if available. Otherwise, a new one will be generated.',
          '优先复用本对话中兼容的 MSA。如果没有，系统会生成一份。');
      }
      note.hidden = !note.textContent;
      checkSelections();
    }

    function render() {
      if (!dialog.open) return;
      byId('researchTitle').textContent = mode === 'msa'
        ? translate('Multiple sequence alignment', '多序列比对') : translate('PPB structure pairing', 'PPB 结构配对');
      notice.hidden = !loading && !error;
      notice.textContent = error ? translate('Could not load the research catalog.', '暂时无法读取研究数据目录。')
        : translate('Loading research data…', '正在加载研究数据…');
      byId('retryResearch').hidden = !error;
      msaForm.hidden = !catalog || mode !== 'msa';
      pairForm.hidden = !catalog || mode !== 'pair';
      if (!catalog) return;
      options(msaDataset, catalog.datasets.map(set => [set.id, label(set, set.id)]));
      const handoff = alignments.find(item => item.id === handoffId);
      const families = catalog.datasets.filter(set => (!handoffId || set.id === handoff?.dataset) &&
        catalog.structures.filter(item => item.dataset === set.id).length > 1);
      options(pairDataset, families.map(set => [set.id, label(set, set.id)]));
      pairDataset.disabled = !!handoffId;
      refreshMsa();
      refreshPair();
    }

    function focusHandoff() {
      if (dialog.open && handoffId && !pairForm.hidden && pairReference.options.length > 1) {
        pairReference.focus({preventScroll:true});
      }
    }

    async function load() {
      if (loading || catalog) return;
      loading = true;
      error = false;
      render();
      try {
        const response = await fetch('/api/chat/research/catalog', {cache:'no-store', signal:AbortSignal.timeout(15000)});
        if (response.status === 401) { authExpired(); return; }
        if (!response.ok) throw new Error('Could not load catalog');
        catalog = validate(await response.json());
      } catch { error = true; }
      finally { loading = false; render(); focusHandoff(); }
    }

    function open(kind, trigger, alignmentId = '') {
      if (!enabled) return;
      mode = kind;
      opener = trigger;
      handoffId = alignmentId;
      if (kind === 'pair' && !handoffId) pairMsa.value = '';
      dialog.showModal();
      render();
      focusHandoff();
      load();
    }

    function run(command) {
      if (submit(command)) dialog.close();
      else {
        notice.hidden = false;
        notice.textContent = translate('Wait for the current task or start a new conversation.', '请等待当前任务结束，或新建对话后再提交。');
      }
    }

    msaDataset.addEventListener('change', refreshMsa);
    msaMethod.addEventListener('change', refreshMsa);
    msaSelection.addEventListener('change', checkSelections);
    for (const field of [pairDataset, pairReference, pairMobile]) field.addEventListener('change', refreshPair);
    pairMsa.addEventListener('change', refreshPair);
    msaForm.addEventListener('submit', event => {
      event.preventDefault();
      if (msaDataset.value && msaSelection.value) run(`/msa ${msaDataset.value} ${msaMethod.value} ${msaSelection.value}`);
    });
    pairForm.addEventListener('submit', event => {
      event.preventDefault();
      if (pairReference.value && pairMobile.value && pairReference.value !== pairMobile.value &&
          (!handoffId || pairMsa.value === handoffId)) {
        run(['/pair', pairReference.value, pairMobile.value, pairMsa.value].filter(Boolean).join(' '));
      }
    });
    byId('openMsaResearch').addEventListener('click', event => open('msa', event.currentTarget));
    byId('openPairResearch').addEventListener('click', event => open('pair', event.currentTarget));
    byId('retryResearch').addEventListener('click', load);
    byId('closeResearch').addEventListener('click', () => dialog.close());
    dialog.addEventListener('close', () => {
      const fallback = opener?.closest('#resultsPanel') ? byId('resultsToggle') : byId('toolsNav');
      const target = opener?.getClientRects().length ? opener : fallback;
      target?.focus({preventScroll:true});
    });
    return {
      open, render,
      setEnabled(value) {
        enabled = value;
        byId('openMsaResearch').hidden = !enabled;
        byId('openPairResearch').hidden = !enabled;
      },
      setAlignments(value) { alignments = value; render(); }
    };
  };
})();
