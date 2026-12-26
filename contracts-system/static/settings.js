'use strict';

const $ = id => document.getElementById(id);
let users = [];
let currentUser = null;
let editingUserId = null;
let resettingUserId = null;

// API request helper
async function apiRequest(url, options = {}) {
    const response = await fetch(url, options);
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
        throw new Error(data.error || "Request failed.");
    }
    return data;
}

// Display messages
function showMessage(message, success = true) {
    const element = $("pageMessage");
    element.textContent = message;
    element.className = success
        ? "message success-message"
        : "message error-message";
    element.hidden = false;
}

function showDialogError(id, message) {
    $(id).textContent = message;
    $(id).hidden = false;
}

// Load users and statistics
async function loadUsers() {
    const results = await Promise.all([apiRequest("/api/users"),
    apiRequest("/api/users/stats")]);
    users = results[0];
    const stats = results[1];
    $("totalUsers").textContent = stats.total_users;
    $("activeUsers").textContent = stats.active_users;
    $("inactiveUsers").textContent = stats.inactive_users;
    renderUsers();
}

// Create table cells
function addCell(row, value) {
    const cell = document.createElement("td");
    cell.textContent = value ?? "—";
    row.appendChild(cell);
    return cell;
}

// Create action buttons
function createButton(label,
    handler,
    extraClass = "") {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "action-button " + extraClass;
    button.textContent = label;
    button.addEventListener("click", handler);
    return button;
}

// Display filtered users
function renderUsers() {
    const table = $("userTable");
    const keyword = $("searchInput").value.trim().toLowerCase();
    const selectedRole = $("roleFilter").value;
    const filtered = users.filter(user => {
        const text = [user.username,
        user.full_name,
        user.email,
        user.role].join(" ").toLowerCase();
        return (text.includes(keyword) &&
        (!selectedRole ||
        user.role === selectedRole));
    });
    table.replaceChildren();
    filtered.forEach(user => {
        const row = document.createElement("tr");
        addCell(row, user.username);
        addCell(row, user.full_name);
        addCell(row, user.email);
        const roleCell = document.createElement("td");
        const role = document.createElement("span");
        role.className = "role-label";
        role.textContent = user.role;
        roleCell.appendChild(role);
        row.appendChild(roleCell);
        const statusCell = document.createElement("td");
        const status = document.createElement("span");
        status.className = user.is_active
            ? "status active-status"
            : "status inactive-status";
        status.textContent = user.is_active
            ? "Active"
            : "Inactive";
        statusCell.appendChild(status);
        row.appendChild(statusCell);
        addCell(row,
        user.last_login
            ? new Date(user.last_login).toLocaleString()
            : "Never");
        const actions = document.createElement("td");
        const editButton = createButton("Edit",
        () => openUserDialog(user));
        const passwordButton = createButton("Reset Password",
        () => openPasswordDialog(user));
        const statusButton = createButton(user.is_active
            ? "Deactivate"
            : "Activate",
        () => changeStatus(user),
        user.is_active
            ? "danger-button"
            : "success-button");
        // Protect current administrator account
        if (user.id === currentUser.id) {
            statusButton.disabled = true;
            statusButton.textContent = "Protected";
        }
        actions.appendChild(editButton);
        actions.appendChild(passwordButton);
        actions.appendChild(statusButton);
        row.appendChild(actions);
        table.appendChild(row);
    });
    if (filtered.length === 0) {
        const row = document.createElement("tr");
        const cell = addCell(row,
        "No users found.");
        cell.colSpan = 7;
        cell.className = "empty-state";
        table.appendChild(row);
    }
    $("resultCount").textContent = "Showing " + filtered.length + " user(s)";
}

// Open create or edit user form
function openUserDialog(user = null) {
    $("userForm").reset();
    $("dialogError").hidden = true;
    editingUserId = user
        ? user.id
        : null;
    $("dialogTitle").textContent = user
        ? "Edit User"
        : "Create User";
    $("passwordGroup").hidden = Boolean(user);
    $("password").required = !user;
    $("password").disabled = Boolean(user);
    $("userRole").disabled = false;
    if (user) {
        $("username").value = user.username;
        $("fullName").value = user.full_name;
        $("email").value = user.email;
        $("userRole").value = user.role;
        if (user.id === currentUser.id) {
            $("userRole").disabled = true;
        }
    }
    $("userDialog").showModal();
}

// Save new or edited user
$("userForm").addEventListener("submit",
    async event => {
    event.preventDefault();
    $("dialogError").hidden = true;
    $("saveUserButton").disabled = true;
    const data = {
        username:
        $("username").value.trim(),
        full_name:
        $("fullName").value.trim(),
        email:
        $("email").value.trim(),
        role:
        $("userRole").value
    };
    if (!editingUserId) {
        data.password = $("password").value;
    }
    const url = editingUserId
        ? "/api/users/" + editingUserId
        : "/api/users";
    const method = editingUserId
        ? "PUT"
        : "POST";
    try {
        const result = await apiRequest(url,
        {
            method: method,
            headers: {
                "Content-Type":
                "application/json"
            },
            body: JSON.stringify(data)
        });
        $("userForm").reset();
        $("userDialog").close();
        showMessage(result.message);
        try {
            await loadUsers();
        } catch (error) {
            showMessage("User saved, but the list could not refresh.", false);
        }
    } catch (error) {
        showDialogError("dialogError", error.message);
    } finally {
        $("saveUserButton").disabled = false;
    }
});

// Activate or deactivate account
async function changeStatus(user) {
    const action = user.is_active
        ? "deactivate"
        : "activate";
    if (!confirm("Are you sure you want to " + action + " account: " + user.username + "?")) {
        return;
    }
    try {
        const result = await apiRequest("/api/users/" + user.id + "/status",
        {
            method: "PATCH",
            headers: {
                "Content-Type":
                "application/json"
            },
            body: JSON.stringify({
                is_active:
                !user.is_active
            })
        });
        showMessage(result.message);
        await loadUsers();
    } catch (error) {
        showMessage(error.message, false);
    }
}

// Open password reset dialog
function openPasswordDialog(user) {
    resettingUserId = user.id;
    $("passwordForm").reset();
    $("passwordError").hidden = true;
    $("resetUserName").textContent = "Account: " + user.username;
    $("passwordDialog").showModal();
}

// Reset password
$("passwordForm").addEventListener("submit",
    async event => {
    event.preventDefault();
    $("passwordError").hidden = true;
    const password = $("newPassword").value;
    const confirmation = $("confirmPassword").value;
    if (password !== confirmation) {
        showDialogError("passwordError",
        "Passwords do not match.");
        return;
    }
    $("resetPasswordButton").disabled = true;
    try {
        const result = await apiRequest("/api/users/" + resettingUserId + "/reset-password",
        {
            method: "POST",
            headers: {
                "Content-Type":
                "application/json"
            },
            body: JSON.stringify({
                password: password
            })
        });
        $("passwordForm").reset();
        $("passwordDialog").close();
        showMessage(result.message);
    } catch (error) {
        showDialogError("passwordError", error.message);
    } finally {
        $("resetPasswordButton").disabled = false;
    }
});

// Page events
$("createUserButton").addEventListener("click",
    () => openUserDialog());
$("cancelUserButton").addEventListener("click",
    () => $("userDialog").close());
$("cancelPasswordButton").addEventListener("click",
    () => $("passwordDialog").close());
$("userDialog").addEventListener("close",
    () => $("userForm").reset());
$("passwordDialog").addEventListener("close",
    () => $("passwordForm").reset());
$("searchInput").addEventListener("input", renderUsers);
$("roleFilter").addEventListener("change", renderUsers);

// Initialize settings
async function initializeSettings() {
    try {
        const auth = await apiRequest("/api/auth/me");
        currentUser = auth.user;
        if (currentUser.role !== "Admin") {
            window.location.replace("/");
            return;
        }
        await loadUsers();
        $("createUserButton").disabled = false;
    } catch (error) {
        showMessage(error.message, false);
        $("userTable").replaceChildren();
    }
}
initializeSettings();
