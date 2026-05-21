// Lexara Single Page Application Controller

// Global App State
const state = {
    activeTab: 'dashboard',
    users: [],
    currentUser: null,
    cases: [],
    reminders: [],
    chatHistory: [],
    selectedCaseId: null
};

// ==========================================================================
// Initialization & Tab Navigation
// ==========================================================================

document.addEventListener('DOMContentLoaded', () => {
    initApp();
    setupEventListeners();
});

async function initApp() {
    await fetchUsers();
    if (state.users.length === 0) {
        // No users in DB yet, show the onboarding user modal
        openModal('modal-user-overlay');
    } else {
        // Set first user as active by default
        const savedUserId = localStorage.getItem('lexara_user_id');
        const defaultUser = state.users.find(u => u.id == savedUserId) || state.users[0];
        setActiveUser(defaultUser.id);
    }
}

function setupEventListeners() {
    // Navigation tabs
    document.querySelectorAll('.nav-item').forEach(button => {
        button.addEventListener('click', () => {
            const tabId = button.getAttribute('data-tab');
            switchTab(tabId);
        });
    });

    // User Select drop-down
    document.getElementById('user-selector').addEventListener('change', (e) => {
        setActiveUser(e.target.value);
    });

    // New User Modal triggers
    document.getElementById('btn-new-user').addEventListener('click', () => {
        document.getElementById('modal-user-title').innerText = "Add New Lawyer Profile";
        document.getElementById('form-user').reset();
        openModal('modal-user-overlay');
    });

    // User Profile Form Submission
    document.getElementById('form-user').addEventListener('submit', async (e) => {
        e.preventDefault();
        const fullname = document.getElementById('user-fullname').value;
        const telegramId = document.getElementById('user-tgid').value;
        const email = document.getElementById('user-email').value;

        try {
            const res = await fetch('/api/users', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ full_name: fullname, telegram_id: telegramId, email: email || null })
            });

            if (!res.ok) throw new Error(await res.text());
            
            const newUser = await res.json();
            closeModal('modal-user-overlay');
            await fetchUsers();
            setActiveUser(newUser.id);
        } catch (err) {
            alert(`Error saving user: ${err.message}`);
        }
    });

    // Case creation trigger
    document.getElementById('btn-add-case').addEventListener('click', () => {
        document.getElementById('modal-case-title-lbl').innerText = "Add Case Profile";
        document.getElementById('btn-save-case').innerText = "Create Case";
        document.getElementById('edit-case-id').value = "";
        document.getElementById('form-case').reset();
        openModal('modal-case-overlay');
    });

    // Case Form Submission (Create or Edit)
    document.getElementById('form-case').addEventListener('submit', async (e) => {
        e.preventDefault();
        if (!state.currentUser) return;

        const caseId = document.getElementById('edit-case-id').value;
        const caseData = {
            title: document.getElementById('case-title').value,
            case_number: document.getElementById('case-suitnumber').value || null,
            court: document.getElementById('case-court').value || null,
            client_name: document.getElementById('case-clientname').value || null,
            client_email: document.getElementById('case-clientemail').value || null,
            status: document.getElementById('case-status-dropdown').value,
            next_date: document.getElementById('case-nextdate').value || null
        };

        const url = caseId ? `/api/cases/${caseId}` : `/api/cases?user_id=${state.currentUser.id}`;
        const method = caseId ? 'PUT' : 'POST';

        try {
            const res = await fetch(url, {
                method: method,
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(caseData)
            });

            if (!res.ok) throw new Error(await res.text());

            closeModal('modal-case-overlay');
            await refreshActiveData();
            if (caseId) {
                // If editing from drawer, refresh the drawer view
                viewCaseDetails(caseId);
            }
        } catch (err) {
            alert(`Error saving case: ${err.message}`);
        }
    });

    // Drawer Edit Case button
    document.getElementById('btn-edit-case-drawer').addEventListener('click', () => {
        if (!state.selectedCaseId) return;
        const currentCase = state.cases.find(c => c.id == state.selectedCaseId);
        if (!currentCase) return;

        document.getElementById('modal-case-title-lbl').innerText = "Edit Case Profile";
        document.getElementById('btn-save-case').innerText = "Save Changes";
        document.getElementById('edit-case-id').value = currentCase.id;

        document.getElementById('case-title').value = currentCase.title;
        document.getElementById('case-suitnumber').value = currentCase.case_number || "";
        document.getElementById('case-court').value = currentCase.court || "";
        document.getElementById('case-clientname').value = currentCase.client_name || "";
        document.getElementById('case-clientemail').value = currentCase.client_email || "";
        document.getElementById('case-status-dropdown').value = currentCase.status;
        
        if (currentCase.next_date) {
            const formattedDate = currentCase.next_date.split('T')[0];
            document.getElementById('case-nextdate').value = formattedDate;
        } else {
            document.getElementById('case-nextdate').value = "";
        }

        openModal('modal-case-overlay');
    });

    // Drawer Conclude Case Button
    document.getElementById('btn-close-case-action').addEventListener('click', async () => {
        if (!state.selectedCaseId || !confirm("Are you sure you want to mark this case as Concluded?")) return;
        try {
            const res = await fetch(`/api/cases/${state.selectedCaseId}`, {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ status: 'concluded' })
            });
            if (!res.ok) throw new Error(await res.text());
            
            closeDrawer();
            await refreshActiveData();
        } catch (err) {
            alert(`Error concluding case: ${err.message}`);
        }
    });

    // Drawer Close Buttons
    document.getElementById('btn-close-drawer').addEventListener('click', closeDrawer);
    document.getElementById('case-drawer-overlay').addEventListener('click', closeDrawer);

    // Modal Add Memory trigger (from drawer)
    document.getElementById('btn-add-memory').addEventListener('click', () => {
        if (!state.selectedCaseId) return;
        document.getElementById('mem-case-id').value = state.selectedCaseId;
        document.getElementById('form-memory').reset();
        openModal('modal-memory-overlay');
    });

    // Memory Form Submission
    document.getElementById('form-memory').addEventListener('submit', async (e) => {
        e.preventDefault();
        const caseId = document.getElementById('mem-case-id').value;
        const memoryData = {
            memory_type: document.getElementById('mem-type').value,
            content: document.getElementById('mem-content').value
        };

        try {
            const res = await fetch(`/api/cases/${caseId}/memories`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(memoryData)
            });

            if (!res.ok) throw new Error(await res.text());

            closeModal('modal-memory-overlay');
            // Refresh details timeline
            if (state.selectedCaseId == caseId) {
                viewCaseDetails(caseId);
            }
        } catch (err) {
            alert(`Error saving memory: ${err.message}`);
        }
    });

    // Reminder Creation Trigger
    document.getElementById('btn-add-reminder').addEventListener('click', () => {
        if (!state.currentUser) return;
        const selectEl = document.getElementById('rem-case-select');
        selectEl.innerHTML = '<option value="">(No Case Link / Custom Reminder)</option>';
        state.cases.forEach(c => {
            selectEl.innerHTML += `<option value="${c.id}">${c.title}</option>`;
        });
        document.getElementById('form-reminder').reset();
        openModal('modal-reminder-overlay');
    });

    // Reminder Form Submission
    document.getElementById('form-reminder').addEventListener('submit', async (e) => {
        e.preventDefault();
        if (!state.currentUser) return;

        const caseIdVal = document.getElementById('rem-case-select').value;
        const reminderData = {
            case_id: caseIdVal ? parseInt(caseIdVal) : null,
            title: document.getElementById('rem-title').value,
            reminder_type: document.getElementById('rem-type').value,
            due_date: document.getElementById('rem-duedate').value,
            notes: document.getElementById('rem-notes').value || null
        };

        try {
            const res = await fetch(`/api/reminders?user_id=${state.currentUser.id}`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(reminderData)
            });

            if (!res.ok) throw new Error(await res.text());

            closeModal('modal-reminder-overlay');
            await refreshActiveData();
        } catch (err) {
            alert(`Error setting reminder: ${err.message}`);
        }
    });

    // Chat Form Submission
    document.getElementById('chat-form').addEventListener('submit', async (e) => {
        e.preventDefault();
        const inputField = document.getElementById('chat-input-field');
        const text = inputField.value.trim();
        if (!text) return;
        
        inputField.value = '';
        await submitChatMessage(text);
    });

    // Cases Tab status filters
    document.querySelectorAll('.filter-btn').forEach(btn => {
        btn.addEventListener('click', () => {
            document.querySelectorAll('.filter-btn').forEach(b => b.classList.remove('active'));
            btn.classList.add('active');
            renderCasesTable(btn.getAttribute('data-status'));
        });
    });

    // Google OAuth Connect trigger button
    document.getElementById('btn-connect-oauth').addEventListener('click', async () => {
        if (!state.currentUser) return;
        try {
            const res = await fetch(`/api/oauth-status?user_id=${state.currentUser.id}`);
            const data = await res.json();
            if (data.url) {
                // Open auth link in new tab
                window.open(data.url, '_blank');
            }
        } catch (err) {
            console.error("OAuth init failed:", err);
        }
    });
}

function switchTab(tabId) {
    state.activeTab = tabId;
    
    // Toggle active classes on sidebar buttons
    document.querySelectorAll('.nav-item').forEach(btn => {
        if (btn.getAttribute('data-tab') === tabId) {
            btn.classList.add('active');
        } else {
            btn.classList.remove('active');
        }
    });

    // Toggle active classes on content panes
    document.querySelectorAll('.tab-pane').forEach(pane => {
        if (pane.id === `tab-${tabId}`) {
            pane.classList.add('active');
        } else {
            pane.classList.remove('active');
        }
    });

    // Update Header active tab text
    const titles = {
        'dashboard': 'Dashboard Overview',
        'cases': 'Case Management',
        'reminders': 'Reminders & Filing Deadlines',
        'chat': 'Lexara AI Playground',
        'metrics': 'Operations & Cost Metrics'
    };
    document.getElementById('current-tab-title').innerText = titles[tabId] || 'Lexara';

    // Fetch tab-specific data if needed
    if (tabId === 'metrics') {
        fetchMetrics();
    }
}

// ==========================================================================
// API Handlers (Retrieve and mutate operations)
// ==========================================================================

async function fetchUsers() {
    try {
        const res = await fetch('/api/users');
        if (res.ok) {
            state.users = await res.json();
            renderUserDropdown();
        }
    } catch (err) {
        console.error('Error loading users:', err);
    }
}

function renderUserDropdown() {
    const dropdown = document.getElementById('user-selector');
    dropdown.innerHTML = '';
    state.users.forEach(u => {
        dropdown.innerHTML += `<option value="${u.id}">${u.full_name} (${u.telegram_id})</option>`;
    });
}

function setActiveUser(userId) {
    const user = state.users.find(u => u.id == userId);
    if (!user) return;
    state.currentUser = user;
    localStorage.setItem('lexara_user_id', userId);
    
    // Update selector
    document.getElementById('user-selector').value = userId;
    
    // Update sidebar / profile labels
    document.getElementById('sidebar-user-name').innerText = user.full_name;
    document.getElementById('welcome-user-name').innerText = user.full_name.split(' ')[0];
    document.getElementById('user-avatar-initial').innerText = user.full_name.charAt(0);
    
    // Reset conversation history
    state.chatHistory = [];
    const chatContainer = document.getElementById('chat-messages');
    chatContainer.innerHTML = `
        <div class="chat-bubble assistant">
            <div class="avatar">L</div>
            <div class="bubble-content">
                <p>Hello Counsel! I am <strong>Lexara</strong>, your legal practice assistant.</p>
                <p>I have loaded your case files. How can I help you today?</p>
                <div class="suggestion-chips">
                    <button onclick="applySuggestion('Create a case called Adeyemi v GTBank, suit number SUIT/OY/123/2026, Oyo State High Court, client Mr Adeyemi')">📁 Create new case</button>
                    <button onclick="applySuggestion('In Adeyemi v GTBank, the court adjourned today to October 12 for hearing of our motion for extension of time.')">⚖️ Update court date</button>
                    <button onclick="applySuggestion('Draft an email to client about the adjournment in Adeyemi v GTBank')">📧 Draft client update email</button>
                    <button onclick="applySuggestion('What is the procedure to file a motion for default judgment in Nigeria?')">📚 Consult knowledge base</button>
                </div>
            </div>
        </div>
    `;

    // Fetch user data
    refreshActiveData();
}

async function refreshActiveData() {
    if (!state.currentUser) return;
    
    // Fetch cases and reminders in parallel
    const casesPromise = fetchCases();
    const remindersPromise = fetchReminders();
    const oauthPromise = checkOAuthStatus();

    await Promise.all([casesPromise, remindersPromise, oauthPromise]);
    
    // Render
    renderDashboard();
    renderCasesTable('all');
    renderRemindersLists();
}

async function fetchCases() {
    try {
        const res = await fetch(`/api/cases?user_id=${state.currentUser.id}`);
        if (res.ok) {
            state.cases = await res.json();
        }
    } catch (err) {
        console.error('Error fetching cases:', err);
    }
}

async function fetchReminders() {
    try {
        const res = await fetch(`/api/reminders?user_id=${state.currentUser.id}`);
        if (res.ok) {
            state.reminders = await res.json();
        }
    } catch (err) {
        console.error('Error fetching reminders:', err);
    }
}

async function checkOAuthStatus() {
    try {
        const res = await fetch(`/api/oauth-status?user_id=${state.currentUser.id}`);
        if (res.ok) {
            const data = await res.json();
            const badge = document.getElementById('oauth-status-icon');
            const desc = document.getElementById('oauth-status-desc');
            const sidebarEmail = document.getElementById('sidebar-user-email');
            
            if (data.connected) {
                badge.innerText = 'Connected';
                badge.className = 'status-badge success';
                desc.innerText = 'Lexara is authenticated. Emails can be sent and Calendar dates sync\'d.';
                sidebarEmail.innerText = 'Google Sync: Active';
            } else {
                badge.innerText = 'Disconnected';
                badge.className = 'status-badge error';
                desc.innerText = 'Connect Gmail and Google Calendar to enable email updates and event scheduling.';
                sidebarEmail.innerText = 'Google Sync: Off';
            }
        }
    } catch (err) {
        console.error('Error checking OAuth status:', err);
    }
}

async function fetchMetrics() {
    if (!state.currentUser) return;
    try {
        const res = await fetch(`/api/metrics?user_id=${state.currentUser.id}`);
        if (res.ok) {
            const metrics = await res.json();
            renderMetrics(metrics);
        }
    } catch (err) {
        console.error('Error loading metrics:', err);
    }
}

// ==========================================================================
// Rendering Layer
// ==========================================================================

function renderDashboard() {
    // Stat values
    const activeCount = state.cases.filter(c => c.status !== 'concluded').length;
    const pendingReminders = state.reminders.filter(r => !r.is_done).length;
    
    document.getElementById('stat-active-cases').innerText = activeCount;
    document.getElementById('stat-pending-reminders').innerText = pendingReminders;

    // Load recent reminders on dashboard (first 5 due)
    const dashboardRemList = document.getElementById('dashboard-reminders-list');
    const pendingItems = state.reminders
        .filter(r => !r.is_done)
        .sort((a, b) => new Date(a.due_date) - new Date(b.due_date))
        .slice(0, 5);

    if (pendingItems.length === 0) {
        dashboardRemList.innerHTML = '<p class="placeholder-text">No upcoming deadlines.</p>';
    } else {
        dashboardRemList.innerHTML = '';
        pendingItems.forEach(r => {
            const dateObj = new Date(r.due_date);
            const formattedDate = dateObj.toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' });
            
            // Check if overdue or due in next 3 days
            const diffDays = Math.ceil((dateObj - new Date()) / (1000 * 60 * 60 * 24));
            const dateClass = diffDays <= 3 ? 'rem-item-date urgent' : 'rem-item-date';

            // Find associated case name
            const caseTitle = r.case_id ? (state.cases.find(c => c.id === r.case_id)?.title || 'Link Case') : 'Custom reminder';

            dashboardRemList.innerHTML += `
                <div class="dashboard-reminder-item">
                    <div class="rem-item-info">
                        <h5>${r.title}</h5>
                        <span>Case: ${caseTitle}</span>
                    </div>
                    <span class="${dateClass}">${formattedDate}</span>
                </div>
            `;
        });
    }

    // Load recent cases on dashboard (first 5 updated)
    const dashboardCaseList = document.getElementById('dashboard-cases-list');
    const activeCases = state.cases
        .filter(c => c.status !== 'concluded')
        .sort((a, b) => new Date(b.updated_at) - new Date(a.updated_at))
        .slice(0, 5);

    if (activeCases.length === 0) {
        dashboardCaseList.innerHTML = '<p class="placeholder-text">No active cases. Create one above.</p>';
    } else {
        dashboardCaseList.innerHTML = '';
        activeCases.forEach(c => {
            const nextDateStr = c.next_date 
                ? new Date(c.next_date).toLocaleDateString('en-GB', { day: '2-digit', month: 'short' }) 
                : 'Not Set';
            
            dashboardCaseList.innerHTML += `
                <div class="dashboard-case-item" onclick="viewCaseDetails(${c.id})">
                    <div class="case-item-info">
                        <h5>${c.title}</h5>
                        <span>Court: ${c.court || '—'} | Next: ${nextDateStr}</span>
                    </div>
                    <span class="status-badge ${c.status}">${c.status}</span>
                </div>
            `;
        });
    }
}

function renderCasesTable(statusFilter) {
    const tableBody = document.getElementById('cases-table-body');
    let filteredCases = state.cases;

    if (statusFilter !== 'all') {
        filteredCases = state.cases.filter(c => c.status === statusFilter);
    }

    if (filteredCases.length === 0) {
        tableBody.innerHTML = `<tr><td colspan="7" class="text-center placeholder-text">No ${statusFilter !== 'all' ? statusFilter : ''} cases found.</td></tr>`;
        return;
    }

    tableBody.innerHTML = '';
    filteredCases.forEach(c => {
        const nextDateStr = c.next_date 
            ? new Date(c.next_date).toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' })
            : '—';
        
        const row = document.createElement('tr');
        row.innerHTML = `
            <td class="bold">${c.title}</td>
            <td>${c.case_number || '—'}</td>
            <td>${c.court || '—'}</td>
            <td>${c.client_name || '—'}</td>
            <td><span class="status-badge ${c.status}">${c.status}</span></td>
            <td class="text-primary bold">${nextDateStr}</td>
            <td class="text-right" onclick="event.stopPropagation()">
                <button class="btn btn-secondary btn-sm" onclick="viewCaseDetails(${c.id})">View Details</button>
            </td>
        `;
        row.addEventListener('click', () => viewCaseDetails(c.id));
        tableBody.appendChild(row);
    });
}

function renderRemindersLists() {
    const pendingList = document.getElementById('pending-reminders-list');
    const completedList = document.getElementById('completed-reminders-list');

    const pendingItems = state.reminders.filter(r => !r.is_done).sort((a,b) => new Date(a.due_date) - new Date(b.due_date));
    const completedItems = state.reminders.filter(r => r.is_done).sort((a,b) => new Date(b.due_date) - new Date(a.due_date));

    // Pending checklist
    if (pendingItems.length === 0) {
        pendingList.innerHTML = '<p class="placeholder-text text-center" style="padding: 20px;">No pending court deadlines.</p>';
    } else {
        pendingList.innerHTML = '';
        pendingItems.forEach(r => {
            const dateStr = new Date(r.due_date).toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' });
            const caseTitle = r.case_id ? (state.cases.find(c => c.id === r.case_id)?.title || 'Link Case') : 'Custom Reminder';
            
            pendingList.innerHTML += `
                <div class="reminder-card-item">
                    <div class="reminder-checkbox-wrapper">
                        <input type="checkbox" class="reminder-check" onchange="toggleReminderDone(${r.id}, true)">
                    </div>
                    <div class="reminder-card-content">
                        <div class="reminder-card-header">
                            <span class="reminder-card-title">${r.title}</span>
                            <span class="reminder-card-type-tag ${r.reminder_type}">${r.reminder_type.replace('_',' ')}</span>
                        </div>
                        ${r.notes ? `<p class="reminder-card-desc">${r.notes}</p>` : ''}
                        <div class="reminder-card-meta">
                            <span>📅 Due: ${dateStr}</span>
                            <span>📁 Case: ${caseTitle}</span>
                        </div>
                    </div>
                    <button class="btn-trash" onclick="deleteReminder(${r.id})" title="Delete Reminder">
                        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg>
                    </button>
                </div>
            `;
        });
    }

    // Completed list
    if (completedItems.length === 0) {
        completedList.innerHTML = '<p class="placeholder-text text-center" style="padding: 20px;">No completed tasks.</p>';
    } else {
        completedList.innerHTML = '';
        completedItems.forEach(r => {
            const dateStr = new Date(r.due_date).toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' });
            const caseTitle = r.case_id ? (state.cases.find(c => c.id === r.case_id)?.title || 'Link Case') : 'Custom Reminder';
            
            completedList.innerHTML += `
                <div class="reminder-card-item completed">
                    <div class="reminder-checkbox-wrapper">
                        <input type="checkbox" class="reminder-check" checked onchange="toggleReminderDone(${r.id}, false)">
                    </div>
                    <div class="reminder-card-content">
                        <div class="reminder-card-header">
                            <span class="reminder-card-title">${r.title}</span>
                            <span class="reminder-card-type-tag ${r.reminder_type}">${r.reminder_type.replace('_',' ')}</span>
                        </div>
                        <div class="reminder-card-meta">
                            <span>📅 Done | Due: ${dateStr}</span>
                            <span>📁 Case: ${caseTitle}</span>
                        </div>
                    </div>
                    <button class="btn-trash" onclick="deleteReminder(${r.id})" title="Delete Record">
                        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg>
                    </button>
                </div>
            `;
        });
    }
}

async function viewCaseDetails(caseId) {
    state.selectedCaseId = caseId;
    const c = state.cases.find(item => item.id == caseId);
    if (!c) return;

    // Populate drawer elements
    document.getElementById('drawer-case-title').innerText = c.title;
    document.getElementById('drawer-case-number').innerText = c.case_number || '—';
    document.getElementById('drawer-case-court').innerText = c.court || '—';
    document.getElementById('drawer-case-client-name').innerText = c.client_name || '—';
    document.getElementById('drawer-case-client-email').innerText = c.client_email || '—';
    
    const statusBadge = document.getElementById('drawer-case-status');
    statusBadge.innerText = c.status;
    statusBadge.className = `status-badge ${c.status}`;

    const dateStr = c.next_date 
        ? new Date(c.next_date).toLocaleDateString('en-GB', { day: '2-digit', month: 'long', year: 'numeric' })
        : 'Not Scheduled';
    document.getElementById('drawer-case-date').innerText = dateStr;

    // Load Timeline memories
    const timelineList = document.getElementById('case-timeline-list');
    timelineList.innerHTML = '<p class="placeholder-text">Loading case timeline...</p>';
    
    try {
        const res = await fetch(`/api/cases/${caseId}/memories`);
        if (!res.ok) throw new Error();
        const memories = await res.json();
        
        if (memories.length === 0) {
            timelineList.innerHTML = '<p class="placeholder-text">No recorded memories for this case.</p>';
        } else {
            timelineList.innerHTML = '';
            // Show newest on top
            memories.sort((a,b) => new Date(b.created_at) - new Date(a.created_at));
            
            memories.forEach(m => {
                const dateObj = new Date(m.created_at);
                const timeStr = dateObj.toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: '2-digit' }) + ' ' + dateObj.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
                
                timelineList.innerHTML += `
                    <div class="timeline-item ${m.memory_type}">
                        <div class="timeline-item-header">
                            <span class="timeline-item-type">${m.memory_type.replace('_',' ')}</span>
                            <span>${timeStr}</span>
                        </div>
                        <div class="timeline-item-content">
                            ${m.content.replace(/\n/g, '<br>')}
                        </div>
                    </div>
                `;
            });
        }
    } catch (err) {
        timelineList.innerHTML = '<p class="placeholder-text text-danger">Error loading case details.</p>';
    }

    openDrawer();
}

function renderMetrics(metrics) {
    document.getElementById('stat-tokens-used').innerText = (metrics.total_tokens || 0).toLocaleString();
    document.getElementById('metrics-total-tokens').innerText = (metrics.total_tokens || 0).toLocaleString();
    document.getElementById('metrics-total-cost').innerText = `$${(metrics.estimated_cost_usd || 0).toFixed(4)}`;

    // Set token usage progress bar (relative to a 50k token standard tier)
    const tokenLimit = 100000;
    const percentage = Math.min(100, Math.round(((metrics.total_tokens || 0) / tokenLimit) * 100));
    document.getElementById('metrics-token-progress').style.width = `${percentage}%`;

    // Render Event frequency bar charts
    const listEl = document.getElementById('metrics-events-list');
    listEl.innerHTML = '';

    const events = metrics.events || {};
    const maxVal = Math.max(...Object.values(events), 1);

    if (Object.keys(events).length === 0) {
        listEl.innerHTML = '<p class="placeholder-text">No activity recorded yet.</p>';
    } else {
        Object.entries(events).forEach(([key, val]) => {
            const widthPct = Math.round((val / maxVal) * 100);
            listEl.innerHTML += `
                <div class="chart-bar-item">
                    <span class="chart-bar-label">${key.replace('_',' ')}</span>
                    <div class="chart-bar-fill-wrapper">
                        <div class="chart-bar-fill" style="width: ${widthPct}%"></div>
                    </div>
                    <span class="chart-bar-val">${val}</span>
                </div>
            `;
        });
    }

    // Render operation logs
    const logsBody = document.getElementById('metrics-logs-body');
    const logs = metrics.logs || [];

    if (logs.length === 0) {
        logsBody.innerHTML = '<tr><td colspan="6" class="text-center placeholder-text">No activity logs.</td></tr>';
    } else {
        logsBody.innerHTML = '';
        logs.forEach(l => {
            const timeStr = new Date(l.created_at).toLocaleString('en-GB');
            const details = l.meta ? JSON.stringify(JSON.parse(l.meta)) : '—';
            logsBody.innerHTML += `
                <tr>
                    <td class="bold" style="white-space:nowrap">${timeStr}</td>
                    <td><span class="status-badge active">${l.event_type}</span></td>
                    <td><code>${l.model || '—'}</code></td>
                    <td class="bold">${l.tokens_used}</td>
                    <td>${l.case_id ? `#${l.case_id}` : '—'}</td>
                    <td style="max-width:300px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title='${details}'>${details}</td>
                </tr>
            `;
        });
    }
}

// ==========================================================================
// Client Actions (Reminders checklists and triggers)
// ==========================================================================

async function toggleReminderDone(reminderId, isDone) {
    try {
        const res = await fetch(`/api/reminders/${reminderId}/toggle?is_done=${isDone}`, {
            method: 'PATCH'
        });
        if (!res.ok) throw new Error();
        
        await refreshActiveData();
    } catch (err) {
        alert('Failed to update reminder.');
        // Re-render to revert check UI
        renderRemindersLists();
    }
}

async function deleteReminder(reminderId) {
    if (!confirm('Delete this deadline?')) return;
    try {
        const res = await fetch(`/api/reminders/${reminderId}`, {
            method: 'DELETE'
        });
        if (!res.ok) throw new Error();
        
        await refreshActiveData();
    } catch (err) {
        alert('Could not delete reminder.');
    }
}

// ==========================================================================
// Lexara Chat Playground & Actions Integration
// ==========================================================================

async function submitChatMessage(messageText) {
    if (!state.currentUser) return;
    
    // Add user message to history UI
    appendChatBubble('user', messageText);

    // Append AI typing indicator
    const typingBubbleId = appendTypingBubble();

    // Prepare history payload for AI
    const historyPayload = state.chatHistory.map(h => ({ role: h.role, content: h.content }));

    try {
        const res = await fetch('/api/chat', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                user_id: state.currentUser.id,
                message: messageText,
                history: historyPayload
            })
        });

        removeTypingBubble(typingBubbleId);

        if (!res.ok) throw new Error(await res.text());

        const data = await res.json();
        
        // Update local history
        state.chatHistory = data.history;

        // Render assistant response
        appendChatBubble('assistant', data.reply, data.confirmations);

        // Update actions executed sidebar panel
        if (data.confirmations && data.confirmations.length > 0) {
            const actionHist = document.getElementById('executed-actions-history');
            const emptyEl = actionHist.querySelector('.empty-list');
            if (emptyEl) emptyEl.remove();

            data.confirmations.forEach(c => {
                const li = document.createElement('li');
                li.className = 'action-success';
                // Remove Markdown asterisks for raw displays
                li.innerText = c.replace(/\*/g, '');
                actionHist.prepend(li);
            });

            // Automatically refresh data since DB models mutated
            await refreshActiveData();
        }

    } catch (err) {
        removeTypingBubble(typingBubbleId);
        appendChatBubble('assistant', `⚠️ Sorry Counsel, I encountered an error communicating with the server: ${err.message}`);
    }
}

function appendChatBubble(sender, text, confirmations = []) {
    const container = document.getElementById('chat-messages');
    const bubble = document.createElement('div');
    bubble.className = `chat-bubble ${sender}`;
    
    // Parse simple formatting: bolding and line breaks
    let formattedText = text
        .replace(/\n/g, '<br>')
        .replace(/\*\*(.*?)\*\*/g, '<strong>$1</strong>')
        .replace(/\*(.*?)\*/g, '<em>$1</em>');
    
    // Check if there are tool ACTION tags remaining and clean them
    formattedText = formattedText.replace(/<ACTION>.*?<\/ACTION>/gs, '');

    const avatarInitial = sender === 'assistant' ? 'L' : state.currentUser.full_name.charAt(0);

    let confirmationsHTML = '';
    if (confirmations && confirmations.length > 0) {
        confirmations.forEach(c => {
            confirmationsHTML += `
                <div class="action-confirm-box">
                    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="20 6 9 17 4 12"/></svg>
                    <span>${c.replace(/\*/g, '')}</span>
                </div>
            `;
        });
    }

    bubble.innerHTML = `
        <div class="avatar">${avatarInitial}</div>
        <div class="bubble-content">
            <p>${formattedText}</p>
            ${confirmationsHTML}
        </div>
    `;

    container.appendChild(bubble);
    container.scrollTop = container.scrollHeight;
}

function appendTypingBubble() {
    const container = document.getElementById('chat-messages');
    const bubble = document.createElement('div');
    const id = 'typing-' + Date.now();
    bubble.id = id;
    bubble.className = 'chat-bubble assistant';
    bubble.innerHTML = `
        <div class="avatar">L</div>
        <div class="bubble-content">
            <div class="typing-dots">
                <span></span>
                <span></span>
                <span></span>
            </div>
        </div>
    `;
    container.appendChild(bubble);
    container.scrollTop = container.scrollHeight;
    return id;
}

function removeTypingBubble(bubbleId) {
    const el = document.getElementById(bubbleId);
    if (el) el.remove();
}

function applySuggestion(text) {
    document.getElementById('chat-input-field').value = text;
    document.getElementById('chat-input-field').focus();
}

// ==========================================================================
// Modal & Drawer Animation Helpers
// ==========================================================================

function openModal(modalId) {
    document.getElementById(modalId).classList.add('active');
}

function closeModal(modalId) {
    document.getElementById(modalId).classList.remove('active');
}

function openDrawer() {
    document.getElementById('case-drawer-overlay').classList.add('active');
    document.getElementById('case-drawer').classList.add('active');
}

function closeDrawer() {
    document.getElementById('case-drawer-overlay').classList.remove('active');
    document.getElementById('case-drawer').classList.remove('active');
    state.selectedCaseId = null;
}
