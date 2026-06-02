$(document).ready(function () {
    const state = {
        records: [],
        filtered: [],
        selectedId: null,
        viewerMode: "email",
        selectedPdfIndex: 0,
        search: "",
        banks: new Set(),
        primaryTags: new Set(),
        assetTags: new Set(),
        dates: new Set(),
        pipeline: {
            running: false,
            phase: "idle",
            message: "Idle",
            error: null
        },
        pipelinePollTimer: null
    };

    const $els = {
        datasetStatus: $("#datasetStatus"),
        searchInput: $("#searchInput"),
        resultSummary: $("#resultSummary"),
        filterStacks: $("#filterStacks"),
        activeFilters: $("#activeFilters"),
        emailList: $("#emailList"),
        listTitle: $("#listTitle"),
        clearFiltersBtn: $("#clearFiltersBtn"),
        pipelineRunBtn: $("#pipelineRunBtn"),
        pipelineBanner: $("#pipelineBanner"),
        newsTickerTrack: $("#newsTickerTrack"),
        tickerUpdated: $("#tickerUpdated"),
        viewerTitle: $("#viewerTitle"),
        viewerMeta: $("#viewerMeta"),
        viewerBadges: $("#viewerBadges"),
        openSourceLink: $("#openSourceLink"),
        previewFrame: $("#previewFrame"),
        emailTab: $("#emailTab"),
        pdfTab: $("#pdfTab"),
        inspectorStatus: $("#inspectorStatus"),
        metaBank: $("#metaBank"),
        metaDate: $("#metaDate"),
        metaPrimary: $("#metaPrimary"),
        metaMarketWrap: $("#metaMarketWrap"),
        metaAssetTags: $("#metaAssetTags"),
        equitySection: $("#equitySection"),
        equityNote: $("#equityNote"),
        pdfList: $("#pdfList")
    };

    // Backwards-compatible raw DOM references for existing code paths
    const elements = {};
    Object.keys($els).forEach((k) => {
        elements[k] = $els[k].get(0);
    });

    function escapeHtml(value) {
        return String(value)
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;")
            .replace(/'/g, "&#39;");
    }

    function cleanText(value) {
        return String(value || "").replace(/\s+/g, " ").trim();
    }

    function formatDate(value) {
        if (!value || value === "Unknown") {
            return "Unknown";
        }
        const parsed = new Date(`${value}T00:00:00`);
        if (Number.isNaN(parsed.getTime())) {
            return value;
        }
        return parsed.toLocaleDateString(undefined, {
            year: "numeric",
            month: "short",
            day: "2-digit"
        });
    }

    function getHtmlUrl(record) {
        return `/filestore/market_research/${encodeURIComponent(record.folder_name)}/emailbody.html`;
    }

    function getPdfUrl(record, index) {
        return `/filestore/market_research/${encodeURIComponent(record.folder_name)}/${encodeURI(record.pdf_attachment[index])}`;
    }

    function getSearchBlob(record) {
        return [
            record.title,
            record.folder_name,
            record.bank,
            record.date,
            record.primary_asset_tag,
            ...(record.asset_tags || []),
            ...(record.companies_mentioned || []),
            ...(record.industry_subindustry || []),
            ...(record.pdf_attachment || [])
        ]
            .map((part) => cleanText(part).toLowerCase())
            .join(" | ");
    }

    function buildCounts(items, getter) {
        const counts = new Map();
        for (const item of items) {
            for (const value of getter(item)) {
                if (!value) continue;
                counts.set(value, (counts.get(value) || 0) + 1);
            }
        }
        return [...counts.entries()].sort((left, right) => left[0].localeCompare(right[0]));
    }

    function renderPipelineState(pipelineState) {
        state.pipeline = {
            running: Boolean(pipelineState.running),
            phase: pipelineState.phase || "idle",
            message: pipelineState.message || "",
            error: pipelineState.error || null
        };

        const isRunning = state.pipeline.running;
        const phaseLabel = state.pipeline.phase === "parsing"
            ? "Parsing"
            : state.pipeline.phase === "classifying"
                ? "Classifying"
                : state.pipeline.phase === "done"
                    ? "Finished"
                    : state.pipeline.phase === "error"
                        ? "Error"
                        : "Idle";

        elements.datasetStatus.textContent = state.pipeline.message || (isRunning ? `${phaseLabel}...` : "Idle");
        elements.datasetStatus.classList.toggle("running", isRunning);
        elements.datasetStatus.classList.toggle("done", state.pipeline.phase === "done");
        elements.datasetStatus.classList.toggle("error", state.pipeline.phase === "error");

        if (elements.pipelineRunBtn) {
            elements.pipelineRunBtn.disabled = isRunning;
            elements.pipelineRunBtn.textContent = isRunning ? `${phaseLabel}...` : "Run parser + classifier";
        }

        if (elements.pipelineBanner) {
            if (isRunning || state.pipeline.phase === "done" || state.pipeline.phase === "error") {
                elements.pipelineBanner.hidden = false;
                elements.pipelineBanner.className = `pipeline-banner ${state.pipeline.phase}`;
                elements.pipelineBanner.textContent = state.pipeline.error
                    ? state.pipeline.message
                    : state.pipeline.message || (isRunning ? `${phaseLabel}...` : "Pipeline idle");
            } else {
                elements.pipelineBanner.hidden = true;
                elements.pipelineBanner.textContent = "";
            }
        }
    }

    async function syncPipelineStatus() {
        try {
            const response = await fetch("/api/pipeline/status", { cache: "no-store" });
            if (!response.ok) {
                return;
            }
            const status = await response.json();
            renderPipelineState(status);
            if (status.running && !state.pipelinePollTimer) {
                state.pipelinePollTimer = window.setInterval(async () => {
                    await syncPipelineStatus();
                    if (!state.pipeline.running) {
                        window.clearInterval(state.pipelinePollTimer);
                        state.pipelinePollTimer = null;
                        await loadRecords();
                    }
                }, 2000);
            }
            if (!status.running && state.pipelinePollTimer) {
                window.clearInterval(state.pipelinePollTimer);
                state.pipelinePollTimer = null;
            }
        } catch (error) {
            // Ignore status refresh failures so the dashboard still loads.
        }
    }

    // News ticker functions
    async function loadNewsTicker() {
        try {
            const res = await fetch('/api/news/headlines', { cache: 'no-store' });
            if (!res.ok) return;
            const payload = await res.json();
            const items = Array.isArray(payload.headlines) ? payload.headlines : [];
            if (!items.length) {
                $els.newsTickerTrack.html('<span class="muted">No headlines available</span>');
                $els.tickerUpdated.text('Last updated: —');
                return;
            }

            // Build clickable items
            const parts = items.map((h) => `<a href="${encodeURI(h.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(h.title || h.source || 'Untitled')}</a>`);
            const content = parts.join('');
            // Duplicate content for smooth looping
            $els.newsTickerTrack.html(content + content);

            // adjust animation duration based on content width
            requestAnimationFrame(() => {
                try {
                    const el = $els.newsTickerTrack.get(0);
                    const parent = el.parentElement;
                    const contentWidth = el.scrollWidth / 2 || 600;
                    const viewWidth = parent.clientWidth || 600;
                    const speed = 100; // pixels per second
                    const duration = Math.max(12, (contentWidth + viewWidth) / speed);
                    el.style.animationDuration = `${duration}s`;
                } catch (e) {
                    // ignore
                }
            });

            const updated = payload.updated_at ? new Date(payload.updated_at) : null;
            $els.tickerUpdated.text(updated ? `Last updated: ${updated.toLocaleString()}` : 'Last updated: —');
        } catch (err) {
            // ignore
        }
    }

    async function startPipeline() {
        try {
            renderPipelineState({ running: true, phase: "queued", message: "Starting parsing and classification...", error: null });
            const response = await fetch("/api/pipeline/run", {
                method: "POST",
                headers: { "Content-Type": "application/json" }
            });
            const status = await response.json();
            renderPipelineState(status);
            if (response.status !== 409) {
                if (elements.pipelineBanner) {
                    elements.pipelineBanner.hidden = false;
                }
                if (status.running) {
                    window.clearInterval(state.pipelinePollTimer);
                    state.pipelinePollTimer = window.setInterval(async () => {
                        await syncPipelineStatus();
                        if (!state.pipeline.running) {
                            window.clearInterval(state.pipelinePollTimer);
                            state.pipelinePollTimer = null;
                            await loadRecords();
                        }
                    }, 2000);
                }
            }
        } catch (error) {
            renderPipelineState({ running: false, phase: "error", message: `Unable to start pipeline: ${error.message}`, error: error.message });
        }
    }

    function renderFilterGroup(title, key, entries) {
        const selected = state[key];
        const chips = entries.map(([value, count]) => {
            const active = selected.has(value) ? "active" : "";
            return `<button class="choice ${active}" type="button" data-filter-key="${key}" data-filter-value="${escapeHtml(value)}">${escapeHtml(value)} <span class="muted">${count}</span></button>`;
        }).join("");
        return `
        <div class="filter-group">
            <h3>${escapeHtml(title)}</h3>
            <div class="choice-grid">${chips || '<span class="muted">No values</span>'}</div>
        </div>
    `;
    }

    function renderFilters() {
        const bankEntries = buildCounts(state.records, (record) => [record.bank]);
        const primaryEntries = buildCounts(state.records, (record) => [record.primary_asset_tag]);
        const assetEntries = buildCounts(state.records, (record) => record.asset_tags || []);
        const dateEntries = buildCounts(state.records, (record) => [record.date]);
        elements.filterStacks.innerHTML = [
            renderFilterGroup("Banks", "banks", bankEntries),
            renderFilterGroup("Asset class", "primaryTags", primaryEntries),
            renderFilterGroup("Sub-asset tags", "assetTags", assetEntries),
            renderFilterGroup("Dates", "dates", dateEntries)
        ].join("");
    }

    function renderActiveFilterChips() {
        const chips = [];
        for (const bank of state.banks) chips.push({ label: `Bank: ${bank}`, key: "banks", value: bank });
        for (const assetClass of state.primaryTags) chips.push({ label: `Class: ${assetClass}`, key: "primaryTags", value: assetClass });
        for (const assetTag of state.assetTags) chips.push({ label: `Tag: ${assetTag}`, key: "assetTags", value: assetTag });
        for (const date of state.dates) chips.push({ label: `Date: ${date}`, key: "dates", value: date });
        elements.activeFilters.innerHTML = chips.length
            ? chips.map((chip) => `<button class="active-chip" type="button" data-remove-filter-key="${chip.key}" data-remove-filter-value="${escapeHtml(chip.value)}"><span>${escapeHtml(chip.label)}</span><span class="remove">×</span></button>`).join("")
            : '<span class="helper">No active filters</span>';
    }

    function matchesSearch(record) {
        if (!state.search) return true;
        return (record.search_blob || "").includes(state.search);
    }

    function matchesSet(record, selectedSet, getter) {
        if (selectedSet.size === 0) return true;
        const values = getter(record);
        for (const value of values) {
            if (selectedSet.has(value)) return true;
        }
        return false;
    }

    function updateFilteredRecords() {
        state.filtered = state.records.filter((record) => {
            return matchesSearch(record)
                && matchesSet(record, state.banks, (item) => [item.bank])
                && matchesSet(record, state.primaryTags, (item) => [item.primary_asset_tag])
                && matchesSet(record, state.assetTags, (item) => item.asset_tags || [])
                && matchesSet(record, state.dates, (item) => [item.date]);
        });
        if (!state.filtered.length) {
            state.selectedId = null;
        } else if (!state.filtered.some((record) => record.folder_name === state.selectedId)) {
            state.selectedId = state.filtered[0].folder_name;
        }
        elements.resultSummary.textContent = `${state.filtered.length} of ${state.records.length} emails shown`;
        if (state.filtered.length) {
            elements.listTitle.textContent = `${state.filtered.length} matching email${state.filtered.length === 1 ? "" : "s"}`;
        } else {
            elements.listTitle.textContent = "No matches";
        }
    }

    function renderList() {
        if (!state.filtered.length) {
            elements.emailList.innerHTML = '<div class="empty-state">No emails match the current search or filters.</div>';
            return;
        }
        elements.emailList.innerHTML = state.filtered.map((record) => {
            const title = record.title || record.folder_name;
            const selected = record.folder_name === state.selectedId ? "selected" : "";
            const tags = [record.primary_asset_tag, ...(record.asset_tags || []).filter((tag) => tag !== record.primary_asset_tag)];
            return `
            <article class="card ${selected}" data-select-id="${escapeHtml(record.folder_name)}">
                <h4 class="card-title">${escapeHtml(title)}</h4>
                <div class="card-subtitle">
                    <span>${escapeHtml(record.bank || "Unknown bank")}</span>
                    <span>${escapeHtml(formatDate(record.date))}</span>
                </div>
                <div class="tag-row">
                    ${tags.map((tag, index) => `<span class="pill ${index === 0 ? "primary" : "sub"}">${escapeHtml(tag)}</span>`).join("")}
                </div>
            </article>
        `;
        }).join("");
    }

    function setActiveTab(mode) {
        state.viewerMode = mode;
        elements.emailTab.classList.toggle("active", mode === "email");
        elements.pdfTab.classList.toggle("active", mode === "pdf");
        updateViewer();
    }

    function renderViewerBadges(record) {
        const badges = [
            `<span class="pill primary">${escapeHtml(record.primary_asset_tag || "Unknown")}</span>`,
            ...(record.asset_tags || []).filter((tag) => tag !== record.primary_asset_tag).map((tag) => `<span class="pill sub">${escapeHtml(tag)}</span>`)
        ];
        elements.viewerBadges.innerHTML = badges.join("");
    }

    function renderInspector(record) {
        if (!record) {
            elements.inspectorStatus.textContent = "No email selected";
            elements.metaBank.textContent = "-";
            elements.metaDate.textContent = "-";
            elements.metaPrimary.textContent = "-";
            elements.metaMarketWrap.textContent = "-";
            elements.metaAssetTags.innerHTML = '';
            elements.pdfList.innerHTML = '<div class="note">Select an email to inspect its attachments and equity metadata.</div>';
            elements.equitySection.classList.add('hidden');
            return;
        }
        elements.inspectorStatus.textContent = `${record.folder_name} · ${record.bank || "Unknown bank"}`;
        elements.metaBank.textContent = record.bank || "Unknown";
        elements.metaDate.textContent = formatDate(record.date);
        elements.metaPrimary.textContent = record.primary_asset_tag || "Unknown";
        elements.metaMarketWrap.textContent = record.market_wrap || "Unknown";
        elements.metaAssetTags.innerHTML = [record.primary_asset_tag, ...(record.asset_tags || []).filter((tag) => tag !== record.primary_asset_tag)].map((tag) => `<div class="meta-chip">${escapeHtml(tag)}</div>`).join("");

        const pdfs = record.pdf_attachment || [];
        elements.pdfList.innerHTML = pdfs.length
            ? pdfs.map((pdf, index) => `<button class="pdf-link ${state.viewerMode === "pdf" && state.selectedPdfIndex === index ? "active" : ""}" type="button" data-pdf-index="${index}"><span>${escapeHtml(pdf)}</span><span class="muted">Open</span></button>`).join("")
            : '<div class="note">No PDF attachments were listed for this email.</div>';

        if ((record.primary_asset_tag || "").toLowerCase() === "equity") {
            elements.equitySection.classList.remove('hidden');
            const companies = record.companies_mentioned || [];
            const industries = record.industry_subindustry || [];
            elements.equityNote.innerHTML = `
            <div style="display:grid; gap:12px;">
                <div><strong style="display:block; margin-bottom:6px; color: var(--muted-strong);">Companies</strong>${companies.length ? companies.map((company) => `<div class="meta-chip">${escapeHtml(company)}</div>`).join("") : '<div class="muted">None identified.</div>'}</div>
                <div><strong style="display:block; margin-bottom:6px; color: var(--muted-strong);">Industry</strong>${industries.length ? industries.map((industry) => `<div class="meta-chip">${escapeHtml(industry)}</div>`).join("") : '<div class="muted">Unknown</div>'}</div>
            </div>
        `;
        } else {
            elements.equitySection.classList.add('hidden');
        }
    }

    function updateViewer() {
        const record = state.records.find((item) => item.folder_name === state.selectedId) || null;
        if (!record) {
            elements.viewerTitle.textContent = "Select an email";
            elements.viewerMeta.innerHTML = '';
            elements.viewerBadges.innerHTML = '';
            elements.previewFrame.removeAttribute("src");
            elements.openSourceLink.href = '#';
            elements.openSourceLink.classList.add('hidden');
            renderInspector(null);
            return;
        }

        const title = record.title || record.folder_name;
        elements.viewerTitle.textContent = title;
        elements.viewerMeta.innerHTML = [
            `<span class="pill">${escapeHtml(record.bank || "Unknown bank")}</span>`,
            `<span class="pill">${escapeHtml(formatDate(record.date))}</span>`,
            `<span class="pill">Folder ${escapeHtml(record.folder_name)}</span>`
        ].join("");
        renderViewerBadges(record);

        const htmlUrl = getHtmlUrl(record);
        elements.openSourceLink.href = htmlUrl;
        elements.openSourceLink.classList.remove('hidden');

        if (state.viewerMode === "pdf" && record.pdf_attachment && record.pdf_attachment[state.selectedPdfIndex]) {
            elements.previewFrame.src = getPdfUrl(record, state.selectedPdfIndex);
        } else {
            state.viewerMode = "email";
            elements.emailTab.classList.add("active");
            elements.pdfTab.classList.remove("active");
            elements.previewFrame.src = htmlUrl;
        }

        renderInspector(record);
    }

    function renderAll() {
        renderFilters();
        renderActiveFilterChips();
        updateFilteredRecords();
        renderList();
        updateViewer();
        elements.clearFiltersBtn.disabled = !(
            state.search || state.banks.size || state.primaryTags.size || state.assetTags.size || state.dates.size
        );
    }

    function setFilterSet(key, value, checked) {
        const target = state[key];
        if (checked) {
            target.add(value);
        } else {
            target.delete(value);
        }
    }

    function toggleFilterValue(key, value) {
        const target = state[key];
        if (target.has(value)) {
            target.delete(value);
        } else {
            target.add(value);
        }
        renderAll();
    }

    function clearFilters() {
        state.search = "";
        state.banks.clear();
        state.primaryTags.clear();
        state.assetTags.clear();
        state.dates.clear();
        elements.searchInput.value = "";
        renderAll();
    }

    function selectRecord(folderName) {
        state.selectedId = folderName;
        state.viewerMode = "email";
        state.selectedPdfIndex = 0;
        renderList();
        updateViewer();
        elements.emailList.querySelectorAll(".card").forEach((node) => {
            node.classList.toggle("selected", node.dataset.selectId === folderName);
        });
    }

    async function loadRecords() {
        const response = await fetch('/response.json');
        if (!response.ok) {
            throw new Error(`Unable to load response.json (${response.status})`);
        }
        const payload = await response.json();
        if (!Array.isArray(payload)) {
            throw new Error('response.json must contain an array');
        }
        state.records = payload.map((record) => ({
            ...record,
            title: record.folder_name,
            pdf_attachment: Array.isArray(record.pdf_attachment) ? record.pdf_attachment : [],
            asset_tags: Array.isArray(record.asset_tags) ? record.asset_tags : [],
            companies_mentioned: Array.isArray(record.companies_mentioned) ? record.companies_mentioned : [],
            industry_subindustry: Array.isArray(record.industry_subindustry) ? record.industry_subindustry : [],
            search_blob: ''
        }));
        state.records.forEach((record) => {
            record.search_blob = getSearchBlob(record);
        });
        state.filtered = [...state.records];
        state.selectedId = state.records[0]?.folder_name || null;
        renderAll();
        if (!state.pipeline.running) {
            elements.datasetStatus.textContent = `${state.records.length} research emails loaded`;
            elements.datasetStatus.classList.remove("running", "done", "error");
        }
    }

    // jQuery event bindings and D3 rendering for filters
    $els.searchInput.on('input', () => {
        state.search = cleanText($els.searchInput.val()).toLowerCase();
        renderAll();
    });

    $els.clearFiltersBtn.on('click', clearFilters);

    $els.pipelineRunBtn.on('click', startPipeline);

    // delegate clicks for filter chips and active removals
    $els.filterStacks.on('click', '[data-filter-key]', function () {
        const $btn = $(this);
        toggleFilterValue($btn.data('filter-key'), $btn.data('filter-value'));
    });

    $els.activeFilters.on('click', '[data-remove-filter-key]', function () {
        const $btn = $(this);
        setFilterSet($btn.data('remove-filter-key'), $btn.data('remove-filter-value'), false);
        renderAll();
    });

    $els.emailList.on('click', '[data-select-id]', function () {
        selectRecord($(this).data('select-id'));
    });

    $els.emailTab.on('click', () => setActiveTab('email'));
    $els.pdfTab.on('click', () => {
        const record = state.records.find((item) => item.folder_name === state.selectedId);
        if (!record || !(record.pdf_attachment || []).length) return;
        state.selectedPdfIndex = 0;
        setActiveTab('pdf');
    });

    $els.pdfList.on('click', '[data-pdf-index]', function () {
        const idx = Number($(this).data('pdf-index'));
        const record = state.records.find((item) => item.folder_name === state.selectedId);
        if (!record) return;
        state.selectedPdfIndex = idx;
        setActiveTab('pdf');
        renderInspector(record);
    });

    async function bootstrap() {
        try {
            await syncPipelineStatus();
            await loadRecords();
            // initialize news ticker and refresh periodically
            await loadNewsTicker();
            setInterval(loadNewsTicker, 60 * 1000);
        } catch (error) {
            $els.datasetStatus.text('Failed to load dashboard data');
            $els.emailList.html(`<div class="error-state">${escapeHtml(error.message)}</div>`);
        }
    }

    // Render filter groups as HTML, ensuring the title (<h3>) is above the choice grid
    function renderFilters() {
        const bankEntries = buildCounts(state.records, (record) => [record.bank]);
        const primaryEntries = buildCounts(state.records, (record) => [record.primary_asset_tag]);
        const assetEntries = buildCounts(state.records, (record) => record.asset_tags || []);
        const dateEntries = buildCounts(state.records, (record) => [record.date]);

        const html = [
            renderFilterGroup("Banks", "banks", bankEntries),
            renderFilterGroup("Asset class", "primaryTags", primaryEntries),
            renderFilterGroup("Sub-asset tags", "assetTags", assetEntries),
            renderFilterGroup("Dates", "dates", dateEntries)
        ].join("");

        $els.filterStacks.html(html);
    }

    // initial boot
    bootstrap();

});
