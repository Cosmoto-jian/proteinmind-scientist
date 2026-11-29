(() => {
  'use strict';

  const byId = id => document.getElementById(id);
  const dialog = byId('resultsPanel');
  const toggle = byId('resultsToggle');
  const close = byId('resultClose');
  const refresh = byId('resultRefresh');
  const content = byId('resultContent');
  const tracePanel = byId('resultTrace');
  const choices = byId('resultChoices');
  const publicSource = byId('resultPublicSource');
  const adenylateKinaseTitle = ['Adenylate kinase structure', '腺苷酸激酶结构'];
  const publicStructureTitles = {
    '4AKE:A': adenylateKinaseTitle,
    '1AKE:A': adenylateKinaseTitle,
    '6B3R:A': ['Mouse Piezo1 structure', '小鼠 Piezo1 结构'],
  };
  const uuid = value => typeof value === 'string' && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value);
  const structureId = value => typeof value === 'string' && /^[0-9][A-Z0-9]{3}:[A-Za-z0-9]$/.test(value);
  const residue = value => typeof value === 'string' && /^[A-Za-z0-9]:-?\d{1,5}[A-Za-z]?$/.test(value);
  const methodLabel = value => value === 'hmmer' ? 'HMMER' : 'MMseqs2';
  const compact = matchMedia('(max-width:1099px)');
  const statusLabels = {
    pending: ['Queued', '排队中'],
    running: ['Running', '运行中'],
    complete: ['Complete', '已完成'],
    failed: ['Failed', '任务失败'],
    unknown: ['Status unknown', '状态未知']
  };
  const inProgress = value => ['pending', 'running'].includes(value);
  const pollEvery = 7000;
  const pollMax = 24;

  window.createResultsPanel = ({translate, authExpired, openPair, onAlignments}) => {
    let session = '';
    let accountMode = false;
    let result = null;
    let available = {};
    let alignments = [];
    let newestAlignment = false;
    let preferred = '';
    let operation = null;
    let viewer;
    let mode = 'overlay';
    let traceRendered = false;
    let needsTrace = true;
    let error = false;
    let refreshAfter = false;
    let timer;
    let polls = 0;
    let opener = toggle;
    const dismissed = new Set();

    function setMode(value) {
      mode = value;
      viewer?.setMode(mode);
      for (const button of dialog.querySelectorAll('[data-result-mode]')) {
        button.setAttribute('aria-pressed', String(button.dataset.resultMode === mode));
      }
    }

    function number(value, decimals = 0) {
      return value.toLocaleString(document.documentElement.lang, {maximumFractionDigits:decimals});
    }

    function addMetric(container, label, value, unit = '') {
      const wrapper = document.createElement('div');
      const term = document.createElement('dt');
      const detail = document.createElement('dd');
      term.textContent = label;
      detail.textContent = value;
      if (unit) {
        const unitLabel = document.createElement('small');
        unitLabel.textContent = unit;
        detail.append(unitLabel);
      }
      wrapper.append(term, detail);
      container.append(wrapper);
    }

    function render() {
      const dot = toggle.querySelector('i');
      dot.hidden = !result;
      dot.dataset.state = result?.status || '';
      if (result) toggle.setAttribute('aria-description', translate(...statusLabels[result.status]));
      else toggle.removeAttribute('aria-description');
      refresh.disabled = !session || !!operation;
      byId('resultNotice').hidden = !operation || !!result;
      byId('resultNotice').textContent = translate('Loading results…', '正在获取结果…');
      byId('resultFetchError').hidden = !error;
      byId('resultFetchError').textContent = result
        ? translate('Could not refresh. Showing the last available result.', '刷新失败，正在展示上一次获取的结果。')
        : translate('Could not load results. Try refreshing.', '暂时无法读取结果，请刷新重试。');
      byId('resultEmpty').hidden = !!operation || !!result || error;
      content.hidden = !result;
      if (!result) return;

      const single = result === available.structure;
      const msa = result === available.msa;
      const pair = result === available.pair;
      const selected = single ? 'structure' : msa ? 'msa' : pair ? 'pair' : 'ppb';
      choices.hidden = Object.values(available).filter(Boolean).length < 2;
      for (const button of choices.children) {
        button.hidden = !available[button.dataset.resultKind];
        button.setAttribute('aria-pressed', String(button.dataset.resultKind === selected));
      }
      const status = byId('resultStatus');
      status.dataset.state = result.status;
      status.textContent = translate(...statusLabels[result.status]);
      byId('resultSource').textContent = single ? 'RCSB PDB'
        : msa ? methodLabel(result.method) : translate('Huawei · PPB', '华为计算 · PPB');
      byId('resultTitle').textContent = single ? translate(...publicStructureTitles[result.receipt])
        : msa ? translate('Multiple sequence alignment', '多序列比对')
        : pair ? translate('Structure pairing', '结构配对')
        : translate('Adenylate kinase conformations', '腺苷酸激酶构象对比');
      byId('resultInputs').textContent = msa ? result.selection : result.inputs.join(' ↔ ');
      byId('resultModes').hidden = single || msa;
      byId('resultRefLabel').textContent = result.inputs?.[0] ?? '';
      byId('resultMobileLabel').textContent = result.inputs?.[1] ?? '';
      byId('resultCanvas').setAttribute('aria-label', single
        ? translate('Interactive C-alpha structure', '可交互的 Cα 结构')
        : translate('Interactive C-alpha structural alignment', '可交互的 Cα 结构叠合'));
      byId('resultComputeDetails').hidden = single || msa;
      byId('resultDownload').hidden = selected !== 'ppb';
      byId('resultDownloadCsv').hidden = !msa && !pair;
      byId('resultPairWithMsa').hidden = !msa;
      publicSource.hidden = !single;
      if (single) publicSource.href = 'https://www.rcsb.org/structure/' + result.inputs[0].split(':')[0];
      else publicSource.removeAttribute('href');

      if (needsTrace) {
        if (result.trace) viewer ||= window.createStructureViewer?.(byId('resultCanvas'));
        traceRendered = !!viewer?.setTrace(result.trace || null, single);
        needsTrace = false;
      }
      tracePanel.hidden = !traceRendered;
      byId('resultDownloadPng').hidden = !pair || !traceRendered;
      byId('resultTraceUnavailable').hidden = msa || traceRendered || result.status !== 'complete';

      const metrics = byId('resultMetrics');
      const details = byId('resultDetails');
      metrics.replaceChildren();
      details.replaceChildren();
      byId('resultMsa').hidden = !msa;
      if (msa) {
        const picker = byId('resultAlignment');
        picker.replaceChildren(...alignments.map(item => new Option(
          `${methodLabel(item.method)} · ${item.selection} · ${item.id.slice(0, 8)}`, item.id)));
        picker.value = result.id;
        byId('resultAlignmentRows').textContent = result.rows.map(row => `${row.accession.padEnd(11)} ${row.alignment}`).join('\n');
        addMetric(metrics, translate('Sequences', '序列数'), number(result.rows.length));
        addMetric(metrics, translate('Alignment columns', '比对列数'), number(result.alignment_columns));
        return;
      }
      if (single) {
        if (traceRendered) addMetric(metrics, translate('Cα residues', 'Cα 残基'), number(result.trace.residues.length));
        return;
      }
      if (Number.isFinite(result.rmsd_angstrom)) {
        addMetric(metrics, 'RMSD', number(result.rmsd_angstrom, 3), 'Å');
      }
      if (Number.isFinite(result.matched_residues)) {
        addMetric(metrics, translate('Matched residues', '匹配残基'), number(result.matched_residues));
      }
      if (result.job_id) addMetric(details, translate('PPB job ID', 'PPB 任务编号'), result.job_id);
      if (pair) {
        addMetric(details, 'MSA', result.alignment_id || translate('PPB sequence matching', 'PPB 序列匹配'));
        const sources = {
          selected: ['Selected for this pairing', '本次配对所选 MSA'],
          reused: ['Reused from this conversation', '复用本对话中的 MSA'],
          computed: ['Generated for this pairing', '本次配对自动生成']
        };
        if (result.alignment_id && Object.hasOwn(sources, result.alignment_selection)) {
          addMetric(details, translate('MSA source', 'MSA 来源'), translate(...sources[result.alignment_selection]));
        }
      }
      if (Number.isFinite(result.edge_count)) {
        addMetric(details, translate('Contact edges', '接触边数'), number(result.edge_count));
      }
      if (Number.isFinite(result.cutoff_angstrom)) {
        addMetric(details, translate('Distance cutoff', '距离阈值'), number(result.cutoff_angstrom, 3) + ' Å');
      }
      if (Number.isFinite(result.compute_seconds)) {
        addMetric(details, translate('Compute time', '计算耗时'), number(result.compute_seconds, 2) + ' s');
      }
      if (traceRendered && Array.isArray(result.trace.residues)) {
        addMetric(details, translate('Aligned Cα pairs', '叠合 Cα 对数'), number(result.trace.residues.length));
      }
    }

    function stopPolling() {
      clearTimeout(timer);
      timer = undefined;
    }

    function schedule() {
      stopPolling();
      if (!dialog.open || document.hidden || !inProgress(available.ppb?.status) || polls >= pollMax) return;
      timer = setTimeout(() => {
        polls += 1;
        load();
      }, pollEvery);
    }

    function openPanel(automatic = false) {
      if (!accountMode || dialog.open) return;
      const previous = document.activeElement;
      if (compact.matches) dialog.showModal();
      else dialog.show();
      toggle.setAttribute('aria-expanded', 'true');
      if (automatic && previous?.isConnected) previous.focus({preventScroll:true});
      else close.focus({preventScroll:true});
    }

    function closePanel({restore = true, dismiss = true} = {}) {
      if (!dialog.open) return;
      if (dismiss && session) dismissed.add(session);
      dialog.close();
      toggle.setAttribute('aria-expanded','false');
      stopPolling();
      if (restore) (opener?.isConnected && !opener.hidden ? opener : toggle).focus({preventScroll:true});
    }

    function selectResult() {
      const selected = available[preferred] || available.pair || available.msa || available.structure || available.ppb || null;
      if (selected === result) return;
      const previousId = result?.id ?? result?.job_id ?? result?.receipt;
      result = selected;
      needsTrace = true;
      if (previousId !== (result?.id ?? result?.job_id ?? result?.receipt)) {
        viewer?.reset();
        setMode('overlay');
        byId('resultComputeDetails').open = false;
      }
    }

    async function load() {
      if (!session || !accountMode) return;
      stopPolling();
      if (operation) {
        refreshAfter = true;
        return;
      }
      const current = session;
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 32000);
      operation = controller;
      error = false;
      render();
      try {
        const response = await fetch('/api/chat/results', {
          headers:{'X-Session-Id':current}, cache:'no-store', signal:controller.signal
        });
        if (operation !== controller) return;
        if (response.status === 401) {
          authExpired();
          return;
        }
        let ppb = null, structure = null, savedAlignments = [], pair = null;
        if (response.status !== 404) {
          if (!response.ok) throw new Error('Results unavailable');
          const data = await response.json();
          ppb = data.result;
          structure = data.structure ?? null;
          savedAlignments = data.research?.alignments ?? [];
          pair = data.research?.pair ?? null;
          if (ppb !== null && (ppb?.kind !== 'ppb_adenylate_kinase'
              || typeof ppb.job_id !== 'string' || !Object.hasOwn(statusLabels, ppb.status)
              || !Array.isArray(ppb.inputs) || ppb.inputs.join(',') !== '4AKE:A,1AKE:A')) {
            throw new Error('Invalid PPB result');
          }
          if (structure !== null && (structure.kind !== 'public_pdb_structure' || structure.status !== 'complete'
              || typeof structure.receipt !== 'string'
              || !Object.hasOwn(publicStructureTitles, structure.receipt) || !Array.isArray(structure.inputs)
              || structure.inputs.length !== 1 || structure.inputs[0] !== structure.receipt)) {
            throw new Error('Invalid public structure');
          }
          if (!Array.isArray(savedAlignments) || savedAlignments.length > 30 || !savedAlignments.every(item =>
            item?.kind === 'research_msa' && uuid(item.id) && typeof item.dataset === 'string' &&
            ['mmseqs2','hmmer'].includes(item.method) && typeof item.selection === 'string' && item.selection.length <= 80 &&
            Number.isInteger(item.alignment_columns) && item.alignment_columns > 0 && item.alignment_columns <= 4096 &&
            Array.isArray(item.rows) && item.rows.length > 0 && item.rows.length <= 30 && item.rows.every(row =>
              typeof row?.accession === 'string' && /^[A-Z0-9]{6,10}$/.test(row.accession) &&
              typeof row.alignment === 'string' && row.alignment.length === item.alignment_columns &&
              /^[A-Za-z.\-*]+$/.test(row.alignment)))) throw new Error('Invalid sequence alignment');
          if (pair !== null && (pair.kind !== 'research_pair' || pair.status !== 'complete' || !uuid(pair.id) ||
              !Array.isArray(pair.inputs) || pair.inputs.length !== 2 || !pair.inputs.every(structureId) ||
              !Number.isFinite(pair.rmsd_angstrom) || pair.rmsd_angstrom < 0 ||
              !Number.isInteger(pair.matched_residues) || pair.matched_residues < 2 || pair.matched_residues > 1500 ||
              (pair.alignment_id != null && !uuid(pair.alignment_id)) || !Array.isArray(pair.correspondence) ||
              pair.correspondence.length !== pair.matched_residues || !pair.correspondence.every(item =>
                residue(item?.reference) && residue(item.mobile)))) throw new Error('Invalid structure pairing');
        }
        if (operation !== controller) return;
        const selectedMsa = newestAlignment ? null : available.msa?.id;
        newestAlignment = false;
        alignments = savedAlignments.map(item => ({...item, status:'complete'}));
        available = {ppb, structure, pair, msa: alignments.find(item => item.id === selectedMsa) || alignments[0]};
        onAlignments(alignments);
        selectResult();
        if (result && !compact.matches && !dismissed.has(current) && !document.hidden) openPanel(true);
      } catch {
        if (operation === controller) error = true;
      } finally {
        clearTimeout(timeout);
        if (operation === controller) {
          operation = null;
          if (refreshAfter) {
            refreshAfter = false;
            load();
          } else {
            render();
            schedule();
          }
        }
      }
    }

    function setConversation(id) {
      id = accountMode ? id : '';
      if (id === session) return;
      operation?.abort();
      operation = null;
      refreshAfter = false;
      stopPolling();
      polls = 0;
      error = false;
      session = id;
      available = {};
      alignments = [];
      newestAlignment = false;
      onAlignments(alignments);
      preferred = '';
      selectResult();
      viewer?.setTrace(null);
      render();
      if (id) load();
    }

    function reveal(trigger = toggle, kind = '') {
      opener = trigger;
      if (kind) {
        preferred = kind;
        selectResult();
      }
      dismissed.delete(session);
      polls = 0;
      openPanel();
      if (!operation) load();
      else render();
    }

    toggle.addEventListener('click', () => dialog.open ? closePanel() : reveal());
    close.addEventListener('click', () => closePanel());
    dialog.addEventListener('cancel', event => {
      event.preventDefault();
      closePanel();
    });
    dialog.addEventListener('keydown', event => {
      if (event.key === 'Escape' && !compact.matches) {
        event.preventDefault();
        closePanel();
      }
    });
    compact.addEventListener('change', () => {
      if (!dialog.open) return;
      dialog.close();
      if (compact.matches) dialog.showModal();
      else dialog.show();
      close.focus({preventScroll:true});
    });
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) stopPolling();
      else schedule();
    });
    refresh.addEventListener('click', () => { polls = 0; load(); });
    byId('resultStartPair').addEventListener('click', event => {
      if (compact.matches) closePanel({restore:false, dismiss:false});
      openPair(event.currentTarget);
    });
    byId('resultPairWithMsa').addEventListener('click', event => {
      if (result !== available.msa) return;
      if (compact.matches) closePanel({restore:false, dismiss:false});
      openPair(event.currentTarget, result.id);
    });
    byId('resultAlignment').addEventListener('change', event => {
      const selected = alignments.find(item => item.id === event.target.value);
      if (!selected) return;
      available.msa = selected;
      selectResult();
      render();
    });
    dialog.addEventListener('click', event => {
      const button = event.target.closest('[data-result-mode]');
      if (button) setMode(button.dataset.resultMode);
    });
    choices.addEventListener('click', event => {
      const button = event.target.closest('[data-result-kind]');
      if (!button) return;
      preferred = button.dataset.resultKind;
      selectResult();
      render();
    });
    byId('resultReset').addEventListener('click', () => viewer?.reset());
    byId('resultZoomOut').addEventListener('click', () => viewer?.zoomBy(1 / 1.2));
    byId('resultZoomIn').addEventListener('click', () => viewer?.zoomBy(1.2));
    function download(blob, filename) {
      if (!blob) return;
      const href = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = href;
      anchor.download = filename;
      anchor.click();
      setTimeout(() => URL.revokeObjectURL(href), 1000);
    }
    byId('resultDownload').addEventListener('click', () => {
      if (!available.ppb || result !== available.ppb) return;
      const fields = ['kind','job_id','inputs','status','matched_residues','rmsd_angstrom','edge_count',
        'cutoff_angstrom','compute_seconds'];
      const summary = Object.fromEntries(fields.map(key => [key, result[key]]));
      const blob = new Blob([JSON.stringify(summary, null, 2) + '\n'], {type:'application/json'});
      download(blob, 'ppb-' + result.job_id.replace(/[^A-Za-z0-9_-]/g, '') + '.json');
    });
    byId('resultDownloadCsv').addEventListener('click', () => {
      if (!(result && (result === available.msa || result === available.pair))) return;
      const msa = result === available.msa;
      const rows = msa
        ? [['accession','alignment'], ...result.rows.map(row => [row.accession, row.alignment])]
        : [['reference_structure','comparison_structure','reference_residue','comparison_residue',
            'rmsd_angstrom','matched_residues','msa_id'],
          ...result.correspondence.map(row => [...result.inputs, row.reference, row.mobile, result.rmsd_angstrom,
            result.matched_residues, result.alignment_id ?? ''])];
      const csv = rows.map(row => row.map(value => '"' + String(value).replaceAll('"', '""') + '"')
        .join(',')).join('\r\n') + '\r\n';
      download(new Blob([csv], {type:'text/csv;charset=utf-8'}), `${msa ? 'msa' : 'ppb'}-${result.id}.csv`);
    });
    byId('resultDownloadPng').addEventListener('click', () => {
      if (!result || result !== available.pair || !traceRendered) return;
      const selected = result;
      requestAnimationFrame(() => {
        const source = byId('resultCanvas');
        if (result !== selected || !source.width || !source.height) return;
        const png = document.createElement('canvas');
        const step = Math.max(18, Math.round(source.width / 20));
        png.width = source.width;
        png.height = source.height + step * 3;
        const context = png.getContext('2d');
        if (!context) return;
        context.fillStyle = '#f9f9f7';
        context.fillRect(0, 0, png.width, png.height);
        context.drawImage(source, 0, 0);
        context.font = `${Math.round(step * .76)}px sans-serif`;
        const drawCaption = (text, color, line) => {
          context.fillStyle = color;
          context.fillText(text, 12, source.height + step * line, png.width - 24);
        };
        if (mode !== 'mobile') drawCaption(selected.inputs[0], '#1e3a5f', 0.8);
        if (mode !== 'reference') drawCaption(selected.inputs[1], '#c0392b', 1.8);
        drawCaption(`RMSD ${selected.rmsd_angstrom.toFixed(3)} Å · n=${selected.matched_residues}`, '#121d2d', 2.8);
        png.toBlob(blob => download(blob, `ppb-${selected.id}.png`), 'image/png');
      });
    });

    return {
      setEnabled(enabled) {
        accountMode = enabled;
        toggle.hidden = !enabled;
      },
      setConversation,
      refreshAfterTool(kind) {
        if (!session) return;
        preferred = kind;
        if (kind === 'msa') newestAlignment = true;
        polls = 0;
        load();
      },
      reveal,
      render
    };
  };
})();
