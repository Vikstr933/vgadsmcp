const snapSingleLimit = 25 * 1024 * 1024;
const snapVideoLimit = 256 * 1024 * 1024;
const snapPartSize = 16 * 1024 * 1024;

async function sendSnapVideo(url, file, confirm, options, feedback, csrf) {
  const count = Math.ceil(file.size / snapPartSize);
  let response;
  let result;
  for (let index = 1; index <= count; index++) {
    feedback(index, count);
    const body = new FormData();
    body.append("confirm", confirm);
    body.append("size", String(file.size));
    if (csrf) body.append("csrf", csrf);
    body.append("file", file.slice((index - 1) * snapPartSize, index * snapPartSize), file.name);
    response = await fetch(url + "/video/" + index, {...options, body});
    result = await response.json();
    if (!response.ok || result.status === "unknown") return {response, result};
    if (index < count && (result.status !== "executing" || result.parts_sent !== index)) {
      throw new Error("Snapchat kunde inte bekräfta videodelen.");
    }
  }
  return {response, result};
}

const snapBrowserForm = document.getElementById("snapchat-upload-form");
if (snapBrowserForm) {
  snapBrowserForm.addEventListener("submit", async event => {
    const files = Array.from(snapBrowserForm.elements.images.files);
    if (!files.some(file => file.size > snapSingleLimit)) return;
    event.preventDefault();
    const status = document.getElementById("snapchat-upload-progress");
    const file = files[0];
    const confirm = snapBrowserForm.elements.confirm.value;
    if (files.length !== 1 || !/\.(mp4|mov)$/i.test(file.name) || file.size > snapVideoLimit) {
      status.textContent = "Välj en MP4- eller MOV-video på högst 256 MiB.";
      return;
    }
    if (!event.isTrusted || confirm.trim().toLocaleLowerCase("sv") !== "godkänn") {
      status.textContent = "Skriv Godkänn för att skicka videon.";
      return;
    }
    const csrf = snapBrowserForm.elements.csrf.value;
    for (const element of snapBrowserForm.elements) element.disabled = true;
    try {
      const {response, result} = await sendSnapVideo(snapBrowserForm.action, file, confirm,
        {method: "POST", credentials: "same-origin", redirect: "error"},
        (index, count) => { status.textContent = "Skickar videodel " + index + " av " + count + "."; },
        csrf);
      if (response.ok) window.location.reload();
      else status.textContent = result.message || "Kontrollera status före ett nytt försök.";
    } catch {
      status.textContent = "Kontrollera status i Viks eller Claude innan du försöker igen.";
    }
  });
}
