// Handle uploads, chat streaming, history, rendering, and user interactions.

let currentMessages = [];
let currentConversationId = null;
let activeStreamState = null;

function getMessageAvatar(role) {
    return role === "user" ? "You" : "AI";
}

function createConversationId() {
    return typeof crypto !== "undefined" && crypto.randomUUID
        ? crypto.randomUUID()
        : `conversation-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function ensureConversationId() {
    if (!currentConversationId) {
        currentConversationId = createConversationId();
    }
    return currentConversationId;
}

async function startNewChat() {
    currentMessages = [];
    currentConversationId = null;
    activeHistoryFilename = null;
    loadHistory();

    const chatWindow = document.getElementById("chat-window");
    if (chatWindow) {
        chatWindow.innerHTML = `
            <div class="message ai-message-row">
                <div class="message-header">
                    <span class="avatar-badge ai-avatar">AI</span>
                </div>
                <div class="ai-message">
                    <h3>Welcome to COMM_IT AI</h3>
                    <p>Connected to Maximo MCP Server + custom overlay tools. Upload OEM manuals or ask Maximo questions:</p>
                    <div class="quick-use-cases">
                        <button type="button" class="use-case-chip" onclick="prefillPrompt('Report a fault: pump leaking oil at BEDFORD priority 2')">1. Help-desk Fault (SR)</button>
                        <button type="button" class="use-case-chip" onclick="sendQuickMessage('Supervisor morning brief')">2. Morning Brief</button>
                        <button type="button" class="use-case-chip" onclick="prefillPrompt('What was done on asset 11340 last time?')">3. Asset History</button>
                        <button type="button" class="use-case-chip" onclick="sendQuickMessage('Storeroom check')">4. Storeroom Check</button>
                        <button type="button" class="use-case-chip" onclick="prefillPrompt('Check asset 11340 against the uploaded manual')">5. Manuals + Maximo</button>
                        <button type="button" class="use-case-chip" onclick="sendQuickMessage('Show maintenance dashboard')">6. Management Q&amp;A</button>
                    </div>
                </div>
                <div class="message-time">
                    ${formatMessageTime()}
                </div>
            </div>
        `;
    }

    const messageBox = document.getElementById("message");
    if (messageBox) {
        messageBox.value = "";
        messageBox.focus();
    }

    const fileInput = document.getElementById("fileUpload");
    if (fileInput) {
        fileInput.value = "";
    }

    renderSelectedFiles();

    try {
        await fetch("/new-chat", { method: "POST" });
    }
    catch (error) {
        console.error("Failed to reset server chat state:", error);
    }
}

function formatMessageTime(date = new Date()) {

    return date.toLocaleTimeString(
        [],
        {
            hour: "2-digit",
            minute: "2-digit"
        }
    );
}

function removeSourceCitations(content) {

    return content.replace(
        /\s*\[Source:\s*[^\]]+\]/gi,
        ""
    ).trim();
}

/*
 * Shared assistant-message renderer.
 * Preserve explicit line breaks in Maximo records (tools, work orders,
 * assets, contracts, locations, counts, etc.) in live replies and history.
 */
function normalizeAssistantLineBreaks(content) {
    let text = String(content ?? "")
        .replace(/\r\n?/g, "\n")
        // Some backend paths can send escaped newline characters instead of
        // actual newlines. Convert those before rendering.
        .replace(/\\n/g, "\n");

    // If a Maximo record arrives as one long line, restore line breaks before
    // common field labels. Normal conversational paragraphs are left alone.
    const looksLikeMaximoRecord =
        /\b(?:Tool\s+\S+|Work Order\s*:?|Asset\s*:?|Contract\s*:?|Location\s*:?)\b/i.test(text) &&
        /\b(?:Description:|Status:|Site:|Location:|Item type:|Priority:|Available in \d+ places:)/i.test(text);

    if (looksLikeMaximoRecord) {
        text = text
            .replace(/\s+(?=(?:Description|Item type|Status|Priority|Site|Location|Asset|Work Order|Contract|Vendor|Company|Start Date|End Date|Total Cost):)/gi, "\n")
            .replace(/\s+(?=Available in \d+ places:)/gi, "\n")
            .replace(/\s+(?=-\s+Site\b)/gi, "\n")
            .replace(/([^\n])\s+(?=Tool\s+\S+\s+Description:)/gi, "$1\n\n");
    }

    return text;
}

function sanitizeHtmlFallback(html) {
    return String(html || "")
        .replace(/<script[\s\S]*?>[\s\S]*?<\/script>/gi, "")
        .replace(/\son[a-z]+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)/gi, "")
        .replace(/javascript:/gi, "");
}

function renderAssistantContent(content) {
    const cleanContent = normalizeAssistantLineBreaks(
        removeSourceCitations(String(content ?? ""))
    );

    if (typeof marked !== "undefined") {
        let html = marked.parse(cleanContent, {
            breaks: true,
            gfm: true
        });

        html = typeof DOMPurify !== "undefined"
            ? DOMPurify.sanitize(html, { USE_PROFILES: { html: true } })
            : sanitizeHtmlFallback(html);

        // "Show N more" links under long tables become buttons (see loadMoreRows).
        html = html.replace(
            /<a\b[^>]*href="#more-([A-Za-z0-9_.-]+)"[^>]*>([^<]*)<\/a>/gi,
            '<button type="button" class="load-more" data-more="$1">$2</button>'
        );

        // "#say-<text>" links are quick replies: a button that sends <text>.
        html = html.replace(
            /<a\b[^>]*href="#say-([^"]+)"[^>]*>([^<]*)<\/a>/gi,
            (match, encoded, label) => {
                let text;
                try {
                    text = decodeURIComponent(encoded);
                } catch (error) {
                    return label;
                }
                return `<button type="button" class="quick-say" data-say="${escapeHtml(text)}">${label}</button>`;
            }
        );

        html = html.replace(
            /<a\s+(?![^>]*\btarget=)/gi,
            '<a target="_blank" rel="noopener noreferrer" '
        );

        // Wrap tables so wide ones scroll sideways without breaking layout.
        html = html
            .replace(/<table\b/gi, '<div class="table-scroll"><table')
            .replace(/<\/table>/gi, "</table></div>");

        return html;
    }

    return escapeHtml(cleanContent).replace(/\n/g, "<br>");
}

/*
 * "Show more" under long tables: fetch the next rows and append them to the
 * table right above the button.
 */
function tableBeforeButton(button) {
    let node = button.closest("p") || button;
    while (node && (node = node.previousElementSibling)) {
        if (node.matches(".table-scroll")) return node.querySelector("table");
        if (node.matches("table")) return node;
        const inner = node.querySelector?.(".table-scroll table, table");
        if (inner) return inner;
    }
    return null;
}

async function loadMoreRows(button) {
    if (button.disabled) return;
    const table = tableBeforeButton(button);
    const label = button.textContent;
    button.disabled = true;
    button.textContent = "Loading…";

    try {
        const response = await fetch("/chat/more", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ token: button.dataset.more })
        });

        if (response.status === 410) {
            button.textContent = "List expired – ask again";
            button.classList.add("expired");
            return;
        }
        if (!response.ok) {
            throw new Error(`HTTP ${response.status}`);
        }

        const data = await response.json();
        const body = table?.tBodies[0] || table?.createTBody();
        const rightAlign = new Set(data.right_align || []);

        if (body) {
            for (const cells of data.rows || []) {
                const row = document.createElement("tr");
                cells.forEach((value, index) => {
                    const cell = document.createElement("td");
                    cell.textContent = value;
                    if (rightAlign.has(index)) cell.style.textAlign = "right";
                    row.appendChild(cell);
                });
                body.appendChild(row);
            }
        }

        const paragraph = button.closest("p");
        const note = paragraph?.querySelector("em");
        if (note) {
            note.textContent = `Showing ${data.shown.toLocaleString()} of ${data.total.toLocaleString()}.`;
        }

        if (data.next_token) {
            button.dataset.more = data.next_token;
            button.textContent = data.next_label;
            button.disabled = false;
        } else {
            button.remove();
        }
    } catch (error) {
        console.error("Show more failed:", error);
        button.textContent = `${label} (failed – try again)`;
        button.disabled = false;
    }
}

document.addEventListener("click", (event) => {
    const say = event.target.closest?.("button.quick-say");
    if (say && say.dataset.say) {
        event.preventDefault();
        sendQuickMessage(say.dataset.say);
        return;
    }
    const button = event.target.closest?.("button.load-more");
    if (button) {
        event.preventDefault();
        loadMoreRows(button);
    }
});

function triggerDownloadUrl(url) {
    if (!url) {
        return;
    }

    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.rel = "noopener noreferrer";

    if (url.startsWith("/download?")) {
        const filenameMatch = url.match(/[?&]filename=([^&]+)/);
        if (filenameMatch) {
            anchor.download = decodeURIComponent(filenameMatch[1]);
        }
    } else if (
        !url.startsWith("/download/tool/") &&
        !url.startsWith("/download/maximo/")
    ) {
        const fileName = url.split("/").pop() || "download.pdf";
        anchor.download = fileName;
    }

    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
}

/* =====================================
   SELECTED FILES
===================================== */

function renderSelectedFiles() {

    const fileInput =
        document.getElementById(
            "fileUpload"
        );

    const selectedFiles =
        document.getElementById(
            "selected-files"
        );

    if (!fileInput || !selectedFiles) {
        return;
    }

    selectedFiles.innerHTML = "";

    Array.from(fileInput.files).forEach(
        (file, index) => {

            const fileItem =
                document.createElement(
                    "div"
                );

            fileItem.className =
                "selected-file";

            fileItem.innerHTML = `
                <span class="selected-file-name" title="${escapeHtml(file.name)}">
                    ${escapeHtml(file.name)}
                </span>
                <button
                    type="button"
                    class="remove-file-button"
                    aria-label="Remove ${escapeHtml(file.name)}"
                    title="Remove file"
                >
                    ×
                </button>
            `;

            fileItem
                .querySelector(
                    ".remove-file-button"
                )
                .addEventListener(
                    "click",
                    () => removeSelectedFile(index)
                );

            selectedFiles.appendChild(
                fileItem
            );
        }
    );
}


function removeSelectedFile(fileIndex) {

    const fileInput =
        document.getElementById(
            "fileUpload"
        );

    if (!fileInput) {
        return;
    }

    const remainingFiles =
        Array.from(fileInput.files).filter(
            (_, index) => index !== fileIndex
        );

    const dataTransfer =
        new DataTransfer();

    remainingFiles.forEach(
        (file) => dataTransfer.items.add(file)
    );

    fileInput.files = dataTransfer.files;
    renderSelectedFiles();
}


document
    .getElementById("fileUpload")
    ?.addEventListener(
        "change",
        renderSelectedFiles
    );

/* =====================================
   FILE UPLOAD
===================================== */

async function uploadFiles() {

    const fileInput =
        document.getElementById(
            "fileUpload"
        );

    if (!fileInput) {
        return;
    }

    const files =
        Array.from(fileInput.files);

    if (files.length === 0) {
        return;
    }

    for (const [index, file] of files.entries()) {

        const formData =
            new FormData();

        formData.append(
            "file",
            file
        );

        const response =
            await fetch(
                `/upload?replace_session=${index === 0}`,
                {
                    method: "POST",
                    body: formData
                }
            );

        const responseText =
            await response.text();
        let result = {};

        try {
            result = responseText
                ? JSON.parse(responseText)
                : {};
        }
        catch {
            result = {
                error: responseText || response.statusText
            };
        }

        if (!response.ok || !result.success) {
            throw new Error(
                result.error ||
                `Upload failed for ${file.name}`
            );
        }

        console.log(
            "Uploaded:",
            result
        );

    }

    fileInput.value = "";
    renderSelectedFiles();
    refreshKnowledgePanelIfOpen();

}

/* =====================================
   SEND MESSAGE
===================================== */

async function sendMessage() {

    if (activeStreamState) {
        return;
    }

    const messageBox =
        document.getElementById(
            "message"
        );

    const message =
        messageBox.value.trim();

    if (!message) {
        return;
    }

    try {
        await uploadFiles();
    }
    catch (error) {
        console.error(error);

        const chatWindow =
            document.getElementById(
                "chat-window"
            );

        chatWindow.innerHTML += `
            <div class="message">
                <div class="ai-message">
                    Upload error: ${escapeHtml(error.message)}
                </div>
            </div>
        `;

        chatWindow.scrollTop =
            chatWindow.scrollHeight;
        return;
    }

    const chatWindow =
        document.getElementById(
            "chat-window"
        );

    chatWindow.innerHTML += `
        <div class="message user-message-row">
            <div class="message-header user-header">
                <span class="avatar-badge user-avatar">You</span>
            </div>
            <div class="user-message">
                ${escapeHtml(message)}
            </div>
            <div class="message-time">
                ${formatMessageTime()}
            </div>
        </div>
    `;

    currentMessages.push({
        role: "user",
        content: message,
        timestamp: new Date().toISOString()
    });

    messageBox.value = "";

    const loadingId =
        "loading-" + Date.now();
    const streamState = {
        paused: false,
        reader: null,
        answer: "",
        abortController: new AbortController()
    };
    activeStreamState = streamState;
    const pauseButton = document.getElementById("pauseStreamButton");
    const sendButton = document.getElementById("sendButton");
    pauseButton.hidden = false;
    sendButton.disabled = true;

    chatWindow.innerHTML += `
        <div
            class="message ai-message-row"
            id="${loadingId}"
        >
            <div class="message-header">
                <span class="avatar-badge ai-avatar">AI</span>
            </div>
            <div class="ai-message">
                <div class="streaming-body">Thinking...</div>
            </div>
            <div class="message-time">
                ${formatMessageTime()}
            </div>
        </div>
    `;

    const loadingElement = document.getElementById(loadingId);
    const handlePause = () => {
        if (!streamState.paused) {
            streamState.paused = true;
            pauseButton.hidden = true;
            if (streamState.reader) {
                streamState.reader.cancel().catch(() => {});
            } else {
                streamState.abortController.abort();
            }
        }
    };
    pauseButton.addEventListener("click", handlePause);

    chatWindow.scrollTop =
        chatWindow.scrollHeight;

    try {

        const response =
            await fetch(
                "/chat/stream",
                {
                    method: "POST",
                    headers: {
                        "Content-Type":
                            "application/json"
                    },
                    signal: streamState.abortController.signal,
                    body: JSON.stringify({
                        message: message,
                        history: currentMessages.slice(0, -1).slice(-8)
                    })
                }
            );

        if (!response.ok) {

            throw new Error(
                `HTTP ${response.status}`
            );

        }

        const reader =
            response.body.getReader();
        streamState.reader = reader;

        const decoder =
            new TextDecoder();

        let answer = "";
        let downloadTriggered = false;

        const updateAnswer = (isFinal = false) => {

            function formatMaximoAnswer(text) {
                return text
                    .replace(
                        /\s+(Description|Item type|Status|Site|Location|Priority|Work Order|Asset|Contract):\s*/gi,
                        "\n\n**$1:** "
                    )
                    .replace(/^Tool\s+([A-Z0-9_-]+)\s+/gim, "**Tool:** $1\n\n")
                    .trim();
            }

            const visibleAnswer =
                removeSourceCitations(answer);

            const answerElement =
                loadingElement?.querySelector(
                    ".streaming-body"
                );

            const trimmedAnswer = visibleAnswer.trim();
            if (
                trimmedAnswer.startsWith("/download?url=") ||
                trimmedAnswer.startsWith("/download/tool/") ||
                trimmedAnswer.startsWith("/download/maximo/")
            ) {
                if (answerElement) {
                    answerElement.textContent = isFinal
                        ? "Download started. Check your browser's downloads."
                        : "Preparing download…";
                }
                if (isFinal && !downloadTriggered) {
                    downloadTriggered = true;
                    triggerDownloadUrl(trimmedAnswer);
                }
                return;
            }

            if (/^https?:\/\//i.test(trimmedAnswer)) {
                if (answerElement) {
                    answerElement.innerHTML = "<span>File download is only available for valid PM procedure requests.</span>";
                }
                return;
            }

            const renderedHtml =
                renderAssistantContent(formatMaximoAnswer(visibleAnswer));

            if (answerElement) {
                answerElement.style.whiteSpace = "pre-wrap";
                answerElement.innerHTML = renderedHtml;
            }
        };

        while (true) {
            if (streamState.paused) {
                break;
            }

            const result = await reader.read();

            answer += decoder.decode(
                result.value || new Uint8Array(),
                {
                    stream: !result.done
                }
            );
            streamState.answer = answer;

            if (answer) {
                updateAnswer();
                chatWindow.scrollTop =
                    chatWindow.scrollHeight;
            }

            if (result.done) {
                break;
            }
        }

        updateAnswer(true);
        if (streamState.paused && !answer) {
            const body = loadingElement?.querySelector(".streaming-body");
            if (body) {
                body.textContent = "Response paused.";
            }
        }
        pauseButton.hidden = true;

        const cleanFinalAnswer = removeSourceCitations(answer);
        if (cleanFinalAnswer.trim()) {
            currentMessages.push({
                role: "assistant",
                content: cleanFinalAnswer.startsWith("/download/")
                    ? "Download started. Check your browser's downloads."
                    : cleanFinalAnswer,
                timestamp: new Date().toISOString()
            });

            if (loadingElement && !streamState.paused) {
                attachApprovalActions(loadingElement, cleanFinalAnswer);
            }
        }

        if (
            typeof hljs !==
            "undefined"
        ) {

            highlightCode();

        }

        addCopyButtons();

        if (cleanFinalAnswer.trim()) {
            await saveChat();
        }

    }
    catch (error) {

        if (streamState.paused) {
            const pausedElement =
                document.getElementById(
                    loadingId
                );

            if (pausedElement) {
                const body = pausedElement.querySelector(".streaming-body");
                if (body && body.textContent.trim() === "Thinking...") {
                    body.textContent = "Response paused.";
                }
            }

            if (streamState.answer && streamState.answer.trim()) {
                currentMessages.push({
                    role: "assistant",
                    content: removeSourceCitations(streamState.answer),
                    timestamp: new Date().toISOString()
                });
                await saveChat();
            }

            chatWindow.scrollTop =
                chatWindow.scrollHeight;
            return;
        }

        console.error(error);

        const loadingElement =
            document.getElementById(
                loadingId
            );

        if (loadingElement) {
            loadingElement.remove();
        }

        chatWindow.innerHTML += `
            <div class="message">
                <div class="ai-message">
                    Error:
                    ${escapeHtml(error.message || "Request failed")}
                </div>
            </div>
        `;
    }

    finally {
        pauseButton.hidden = true;
        pauseButton.removeEventListener("click", handlePause);
        sendButton.disabled = false;
        if (activeStreamState === streamState) {
            activeStreamState = null;
        }
    }

    chatWindow.scrollTop =
        chatWindow.scrollHeight;

}

/* =====================================
   SAVE CHAT
===================================== */

async function saveChat() {

    if (
        currentMessages.length === 0
    ) {
        return;
    }

    try {

        ensureConversationId();

        await fetch(
            "/save-chat",
            {
                method: "POST",
                headers: {
                    "Content-Type":
                        "application/json"
                },
                body: JSON.stringify({

                    title:
                        currentMessages[0]
                        .content
                        .substring(0, 40),

                    messages:
                        currentMessages,
                    conversation_id:
                        currentConversationId

                })
            }
        );

        loadHistory();

    }
    catch (error) {

        console.error(
            error
        );

    }

}

/* =====================================
   LOAD HISTORY
===================================== */

let activeHistoryFilename = null;

function formatHistoryTimestamp(isoString) {
    if (!isoString) {
        return "";
    }
    const parsed = new Date(isoString);
    if (Number.isNaN(parsed.getTime())) {
        return "";
    }
    return parsed.toLocaleDateString([], {
        month: "short",
        day: "numeric"
    });
}

function attachApprovalActions(messageRow, rawText) {
    const text = String(rawText || "");
    const legacyPrompt = /Approval required:/i.test(text) && /Reply YES to continue\./i.test(text);
    const confirmPrompt = /Please confirm:/i.test(text) && /Reply \*{0,2}YES\*{0,2}/i.test(text);
    if (!legacyPrompt && !confirmPrompt) {
        return;
    }
    const aiMessage = messageRow.querySelector(".ai-message");
    if (!aiMessage || aiMessage.querySelector(".approval-actions")) {
        return;
    }

    const actions = document.createElement("div");
    actions.className = "approval-actions";

    const approveBtn = document.createElement("button");
    approveBtn.type = "button";
    approveBtn.className = "approval-btn approve";
    approveBtn.textContent = confirmPrompt ? "Yes, go ahead" : "Approve & Execute (YES)";
    approveBtn.addEventListener("click", () => {
        actions.remove();
        sendQuickMessage("YES");
    });

    const cancelBtn = document.createElement("button");
    cancelBtn.type = "button";
    cancelBtn.className = "approval-btn cancel";
    cancelBtn.textContent = confirmPrompt ? "Cancel" : "Dismiss";
    cancelBtn.addEventListener("click", () => {
        actions.remove();
        if (confirmPrompt) {
            sendQuickMessage("cancel");
        }
    });

    actions.appendChild(approveBtn);
    actions.appendChild(cancelBtn);
    aiMessage.appendChild(actions);
}

function prefillPrompt(text) {
    const messageBox = document.getElementById("message");
    if (!messageBox) {
        return;
    }
    messageBox.value = text;
    messageBox.focus();
}

function sendQuickMessage(text) {
    const messageBox = document.getElementById("message");
    if (!messageBox || activeStreamState) {
        return;
    }
    messageBox.value = text;
    sendMessage();
}

async function refreshSystemHealth() {
    const badge = document.getElementById("systemStatusBadge");
    const mcpBadge = document.getElementById("mcpStatusBadge");
    if (!badge) {
        return;
    }
    try {
        const [res, mcpRes] = await Promise.all([
            fetch("/health?check_llm=true"),
            fetch("/mcp/status").catch(() => null)
        ]);
        if (!res.ok) {
            throw new Error(`HTTP ${res.status}`);
        }
        const data = await res.json();
        const maximoOk = Boolean(data.maximo_configured);
        const llmOk = Boolean(data.llm_available);
        badge.classList.remove("ok", "warn");
        if (maximoOk && llmOk) {
            badge.classList.add("ok");
            badge.textContent = "Maximo + AI Ready";
        } else if (maximoOk) {
            badge.classList.add("warn");
            badge.textContent = "Maximo Ready (AI Offline)";
        } else {
            badge.classList.add("warn");
            badge.textContent = "Check Config";
        }

        if (mcpBadge && mcpRes && mcpRes.ok) {
            const mcpData = await mcpRes.json();
            mcpBadge.classList.remove("ok", "warn");
            if (mcpData.provider === "gateway" && mcpData.gateway_tool_count) {
                const ibmCount = (mcpData.remote_tools || []).length;
                mcpBadge.classList.add(ibmCount ? "ok" : "warn");
                mcpBadge.textContent = `MCP Gateway (${mcpData.gateway_tool_count} tools, ${ibmCount} IBM)`;
                mcpBadge.title = ibmCount
                    ? `Gateway proxies IBM Maximo MCP at ${mcpData.remote_url}`
                    : "Gateway running; IBM Maximo MCP not reachable (custom tools still work)";
            } else if (mcpData.remote_url && (mcpData.remote_tools || []).length > 0) {
                mcpBadge.classList.add("ok");
                mcpBadge.textContent = `Maximo MCP (${mcpData.remote_tools.length}) + Overlay`;
                mcpBadge.title = `Remote: ${mcpData.remote_url} | Local mcp_server.py on hold: ${mcpData.local_mcp_on_hold}`;
            } else {
                mcpBadge.classList.add("warn");
                mcpBadge.textContent = `MCP: ${mcpData.provider || "local"}`;
            }
        }
    } catch {
        badge.classList.remove("ok");
        badge.classList.add("warn");
        badge.textContent = "Backend Offline";
        if (mcpBadge) {
            mcpBadge.classList.remove("ok");
            mcpBadge.classList.add("warn");
            mcpBadge.textContent = "MCP Offline";
        }
    }
}

async function loadKnowledgePanel() {
    const statsEl = document.getElementById("knowledge-stats");
    const contextEl = document.getElementById("knowledge-context");
    const recordsEl = document.getElementById("knowledge-records");
    if (!statsEl || !contextEl || !recordsEl) {
        return;
    }

    try {
        const [statsRes, explorerRes] = await Promise.all([
            fetch("/knowledge/stats"),
            fetch("/knowledge/explorer")
        ]);
        const stats = await statsRes.json();
        const explorer = await explorerRes.json();

        statsEl.innerHTML = `
            <div class="knowledge-stat"><strong>${Number(stats.files || 0)}</strong><span>Files</span></div>
            <div class="knowledge-stat"><strong>${Number(stats.chunks || 0)}</strong><span>Chunks</span></div>
            <div class="knowledge-stat"><strong>${Math.round(Number(stats.characters || 0) / 1000)}k</strong><span>Chars</span></div>
        `;
        contextEl.textContent = `Context: ${stats.context_id || "none"}`;

        const records = Array.isArray(explorer.records) ? explorer.records : [];
        if (records.length === 0) {
            recordsEl.innerHTML = `<div class="knowledge-empty">No files indexed in the current session. Upload a PDF, CSV, or Excel file to inspect its chunks here.</div>`;
            return;
        }

        recordsEl.innerHTML = "";
        records.slice(0, 40).forEach(rec => {
            const card = document.createElement("div");
            card.className = "knowledge-record";
            card.innerHTML = `
                <div class="knowledge-record-title">
                    <span title="${escapeHtml(rec.filename || "")}">${escapeHtml(rec.filename || "")}</span>
                    <span>#${Number(rec.chunk_index || 0)}</span>
                </div>
                <div class="knowledge-record-meta">${escapeHtml(rec.file_type || "")} · ${Number(rec.characters || 0)} chars</div>
                <div class="knowledge-record-preview">${escapeHtml(rec.preview || "")}</div>
            `;
            recordsEl.appendChild(card);
        });
    } catch (error) {
        recordsEl.innerHTML = `<div class="knowledge-empty">Could not load knowledge stats: ${escapeHtml(error.message || "")}</div>`;
    }
}

function refreshKnowledgePanelIfOpen() {
    const panel = document.getElementById("knowledge-panel");
    if (panel && !panel.hidden) {
        loadKnowledgePanel();
    }
}

async function loadHistory() {

    try {

        let chats = [];
        const detailsResponse = await fetch("/history/details");
        if (detailsResponse.ok) {
            chats = await detailsResponse.json();
        } else {
            const response = await fetch("/history");
            const names = await response.json();
            chats = names.map(name => ({ filename: name, title: name }));
        }

        const container =
            document.getElementById(
                "conversation-list"
            );

        if (!container) {
            return;
        }

        container.innerHTML = "";

        chats.forEach(entry => {

            const filename = typeof entry === "string" ? entry : entry.filename;
            const title = (typeof entry === "object" && entry.title) ? entry.title : filename;
            const dateLabel = typeof entry === "object" ? formatHistoryTimestamp(entry.created_at) : "";
            const msgCount = typeof entry === "object" && entry.message_count ? `${entry.message_count} msgs` : "";
            const metaText = [dateLabel, msgCount].filter(Boolean).join(" · ");

            const row = document.createElement("div");
            row.className = "chat-row";

            const item = document.createElement("div");
            item.className = "chat-item" + (filename === activeHistoryFilename ? " active" : "");
            item.dataset.filename = filename;
            item.title = title;

            const titleSpan = document.createElement("span");
            titleSpan.className = "chat-item-title";
            titleSpan.textContent = title;
            item.appendChild(titleSpan);

            if (metaText) {
                const metaSpan = document.createElement("span");
                metaSpan.className = "chat-item-meta";
                metaSpan.textContent = metaText;
                item.appendChild(metaSpan);
            }

            item.addEventListener("click", () => loadChat(filename));

            const deleteButton = document.createElement("button");
            deleteButton.type = "button";
            deleteButton.className = "delete-btn";
            deleteButton.textContent = "🗑";
            deleteButton.setAttribute("aria-label", `Delete ${title}`);
            deleteButton.addEventListener("click", (event) => {
                event.stopPropagation();
                deleteChat(filename);
            });

            row.appendChild(item);
            row.appendChild(deleteButton);
            container.appendChild(row);

        });

    }
    catch (error) {

        console.error(
            error
        );

    }

}

/* =====================================
   LOAD CHAT
===================================== */

async function loadChat(
    filename
) {

    try {

        const [response, metaResponse] = await Promise.all([
            fetch(`/history/${encodeURIComponent(filename)}`),
            fetch(`/history/${encodeURIComponent(filename)}/meta`).catch(() => null)
        ]);

        const messages =
            await response.json();

        if (metaResponse && metaResponse.ok) {
            const meta = await metaResponse.json();
            currentConversationId = meta.conversation_id || createConversationId();
        } else {
            currentConversationId = createConversationId();
        }
        activeHistoryFilename = filename;
        loadHistory();

        currentMessages =
            [...messages];

        const chatWindow =
            document.getElementById(
                "chat-window"
            );

        chatWindow.innerHTML = "";

        messages.forEach(msg => {

            let content = escapeHtml(
                removeSourceCitations(msg.content)
            );

            if (msg.role === "assistant") {
                content = renderAssistantContent(msg.content);
            }

            chatWindow.innerHTML += `
                <div class="message ${msg.role === "user" ? "user-message-row" : "ai-message-row"}">
                    <div class="message-header ${msg.role === "user" ? "user-header" : ""}">
                        <span class="avatar-badge ${msg.role === "user" ? "user-avatar" : "ai-avatar"}">${getMessageAvatar(msg.role)}</span>
                    </div>

                    <div class="${
                        msg.role === "user"
                        ? "user-message"
                        : "ai-message"
                    }">

                        ${content}

                    </div>

                    ${msg.timestamp ? `
                        <div class="message-time">
                            ${formatMessageTime(new Date(msg.timestamp))}
                        </div>
                    ` : ""}

                </div>
            `;

        });

        if (
            typeof hljs !==
            "undefined"
        ) {

            highlightCode();

        }

        addCopyButtons();

    }
    catch (error) {

        console.error(
            error
        );

    }

}

/* =====================================
   DELETE CHAT
===================================== */

async function deleteChat(
    filename
) {

    const confirmed =
        confirm(
            `Delete ${filename}?`
        );

    if (!confirmed) {
        return;
    }

    await fetch(
        `/history/${encodeURIComponent(filename)}`,
        {
            method: "DELETE"
        }
    );

    loadHistory();

}

/* =====================================
   CODE HIGHLIGHT
===================================== */

function highlightCode() {

    document
        .querySelectorAll(
            "pre code"
        )
        .forEach(block => {

            hljs.highlightElement(
                block
            );

        });

}

/* =====================================
   COPY BUTTONS
===================================== */

function addCopyButtons() {

    document
        .querySelectorAll(
            "pre"
        )
        .forEach(block => {

            if (
                block.querySelector(
                    ".copy-btn"
                )
            ) {
                return;
            }

            const button =
                document.createElement(
                    "button"
                );

            button.className =
                "copy-btn";

            button.innerText =
                "Copy";

            button.onclick =
                async () => {

                    const code =
                        block.querySelector(
                            "code"
                        );

                    if (!code) {
                        return;
                    }

                    await navigator
                        .clipboard
                        .writeText(
                            code.innerText
                        );

                    button.innerText =
                        "Copied!";

                    setTimeout(
                        () => {

                            button.innerText =
                                "Copy";

                        },
                        2000
                    );

                };

            block.appendChild(
                button
            );

        });

}

/* =====================================
   HELPERS
===================================== */

function escapeHtml(text) {

    const div =
        document.createElement(
            "div"
        );

    div.innerText = text;

    return div.innerHTML;

}

/* =====================================
   LAUNCH FROM MAXIMO
   A Maximo "Launch in Context" button opens this page as
   /?mx=workorder&id=2006&site=BEDFORD and the record is looked up at once.
   The URL only picks a record type and id: free text is never taken from it,
   so a link cannot send "YES" or a change request on the user's behalf.
===================================== */

const MAXIMO_LAUNCH_QUESTIONS = {
    workorder: (id, site) => `show work order ${id}${site ? ` at ${site}` : ""}`,
    asset: (id, site) => `show asset ${id}${site ? ` at ${site}` : ""}`,
    location: (id, site) => `show location ${id}${site ? ` at ${site}` : ""}`,
    po: (id, site) => `show PO ${id}${site ? ` at ${site}` : ""}`,
    pr: (id, site) => `show PR ${id}${site ? ` at ${site}` : ""}`,
    sr: (id) => `show service request ${id}`
};
const MAXIMO_LAUNCH_VALUE = /^[A-Za-z0-9][A-Za-z0-9._\/-]{0,29}$/;

// One generic launch entry for every app (mx=auto): Maximo fills in only the
// fields the current record has. Checked in this order because a work order
// or service request also carries an asset and a location.
const MAXIMO_AUTO_KEYS = [
    ["wonum", "workorder"],
    ["ticketid", "sr"],
    ["ponum", "po"],
    ["prnum", "pr"],
    ["assetnum", "asset"],
    ["location", "location"]
];

function launchValue(params, name) {
    const value = (params.get(name) || "").trim();
    // Empty, or left as "{wonum}" because the record has no such field.
    if (!value || value.includes("{") || value.includes("}")) {
        return "";
    }
    return value;
}

function maximoLaunchQuestion() {
    const params = new URLSearchParams(window.location.search);
    const mx = (params.get("mx") || "").toLowerCase();
    let type = mx;
    let id = launchValue(params, "id");
    if (mx === "auto") {
        const found = MAXIMO_AUTO_KEYS.find(([name]) => launchValue(params, name));
        if (!found) {
            return null;
        }
        type = found[1];
        id = launchValue(params, found[0]);
    }
    const build = MAXIMO_LAUNCH_QUESTIONS[type];
    const site = launchValue(params, "site");
    if (!build || !MAXIMO_LAUNCH_VALUE.test(id) || (site && !MAXIMO_LAUNCH_VALUE.test(site))) {
        return null;
    }
    return build(id.toUpperCase(), site.toUpperCase());
}

function runMaximoLaunch() {
    const question = maximoLaunchQuestion();
    if (window.location.search) {
        // Drop the parameters so a page reload does not ask again.
        history.replaceState(null, "", window.location.pathname);
    }
    if (question) {
        sendQuickMessage(question);
    }
}

/* =====================================
   STARTUP
===================================== */

document.addEventListener(
    "DOMContentLoaded",
    () => {

        loadHistory();
        refreshSystemHealth();

        const knowledgePanel = document.getElementById("knowledge-panel");
        document.getElementById("toggleKnowledgeButton")?.addEventListener("click", () => {
            if (!knowledgePanel) {
                return;
            }
            knowledgePanel.hidden = !knowledgePanel.hidden;
            if (!knowledgePanel.hidden) {
                loadKnowledgePanel();
            }
        });
        document.getElementById("closeKnowledgeButton")?.addEventListener("click", () => {
            if (knowledgePanel) {
                knowledgePanel.hidden = true;
            }
        });
        document.getElementById("refreshKnowledgeButton")?.addEventListener("click", loadKnowledgePanel);
        document.getElementById("rebuildRagButton")?.addEventListener("click", async () => {
            await fetch("/rebuild-rag", { method: "POST" });
            loadKnowledgePanel();
        });

        const messageBox =
            document.getElementById(
                "message"
            );

        document
            .getElementById("newChatButton")
            ?.addEventListener(
                "click",
                startNewChat
            );

        if (
            messageBox
        ) {

            messageBox.addEventListener(
                "keydown",
                function(event) {

                    if (
                        event.key === "Enter" &&
                        !event.shiftKey
                    ) {

                        event.preventDefault();

                        sendMessage();

                    }

                }
            );

        }

        runMaximoLaunch();

        console.log(
            "COMM_IT AI Ready"
        );

    }
);