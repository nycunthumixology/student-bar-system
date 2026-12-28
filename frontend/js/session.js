const sessionChannel = typeof BroadcastChannel === "function" && new BroadcastChannel("bar-account");
if (sessionChannel) sessionChannel.onmessage = () => location.replace("/");

async function logout() {
  try {
    const result = await fetch("/api/auth/logout", {method: "POST"});
    if (!result.ok && result.status !== 401) throw new Error();
    if (sessionChannel) sessionChannel.postMessage("logout");
    location.replace("/login.html");
  } catch { alert("登出失敗，請確認連線後重試。"); }
}

const sessionReady = (async () => {
  const form = document.querySelector("#login");
  if (form) {
    form.onsubmit = async event => {
      event.preventDefault();
      const button = form.querySelector("button");
      button.disabled = true;
      const error = form.querySelector('[role="alert"]');
      error.textContent = "";
      try {
        const res = await fetch("/api/auth/login", {
          method:"POST", headers:{"Content-Type":"application/json"},
          body:JSON.stringify({name:form.elements.username.value, password:form.elements.password.value})
        });
        if (!res.ok) {
          error.textContent = res.status === 401 ? (await res.json()).detail : "服務尚未就緒，請聯絡管理員。";
          return;
        }
        if (sessionChannel) sessionChannel.postMessage("login");
        location.replace("/");
      } catch { error.textContent = "無法連線，請重試。"; }
      finally { form.elements.password.value = ""; button.disabled = false; }
    };
    return;
  }
  const res = await fetch("/api/auth/me");
  if (!res.ok) { location.replace("/login.html"); return; }
  const user = await res.json();
  const admin = document.querySelector('.role-links a[href="/manager.html"]');
  if (admin) {
    if (!user.is_admin) admin.querySelector("small").textContent = "唯讀 · 營業額、庫存與歷史";
    admin.hidden = false;
  }
  const button = document.getElementById("staff-change") || document.createElement("button");
  button.type = "button";
  button.className = "btn btn-small btn-ghost";
  if (button.id) {
    document.getElementById("staff-name").textContent = user.name;
    button.textContent = "登出換人";
  } else {
    button.textContent = user.name + " · 登出";
    document.querySelector(".topbar-conn, .topbar, .landing").append(button);
  }
  button.onclick = logout;
  return user;
})();
window.addEventListener("pageshow", event => { if (event.persisted) location.reload(); });
