import * as THREE from "https://cdn.jsdelivr.net/npm/three@0.164.1/build/three.module.js";
import { OrbitControls } from "https://cdn.jsdelivr.net/npm/three@0.164.1/examples/jsm/controls/OrbitControls.js";
import { GLTFLoader } from "https://cdn.jsdelivr.net/npm/three@0.164.1/examples/jsm/loaders/GLTFLoader.js";

const $ = id => document.getElementById(id);
const apiInput = $("api");
apiInput.value = (window.APP_CONFIG?.API_BASE || "").replace(/\/$/, "");
let currentJob = null, modelUrl = null, renderer, scene, camera, controls, frame;

$("zoom").addEventListener("input", e => $("zoomValue").textContent = e.target.value);

function initViewer() {
  const host = $("viewer");
  scene = new THREE.Scene();
  scene.background = new THREE.Color(0x0b0f16);
  camera = new THREE.PerspectiveCamera(45, host.clientWidth/host.clientHeight, 0.1, 100000);
  camera.position.set(0, -1500, 1200);
  renderer = new THREE.WebGLRenderer({antialias:true, alpha:false});
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  renderer.setSize(host.clientWidth, host.clientHeight);
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  host.innerHTML = "";
  host.appendChild(renderer.domElement);
  scene.add(new THREE.HemisphereLight(0xcbdcff, 0x303b4b, 2.0));
  const light = new THREE.DirectionalLight(0xffffff, 2.4);
  light.position.set(-500, -700, 1400); scene.add(light);
  controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  const grid = new THREE.GridHelper(3000, 30, 0x30394b, 0x202938);
  grid.rotation.x = Math.PI/2; scene.add(grid);
  const axes = new THREE.AxesHelper(120); scene.add(axes);
  const resize = new ResizeObserver(() => {
    const w=host.clientWidth,h=host.clientHeight;
    camera.aspect=w/h;camera.updateProjectionMatrix();renderer.setSize(w,h);
  });
  resize.observe(host);
  const animate=()=>{frame=requestAnimationFrame(animate);controls.update();renderer.render(scene,camera)};
  animate();
}
initViewer();

function setStatus(message, progress) {
  $("status").textContent = message;
  if (progress !== undefined) $("bar").style.width = `${Math.max(0,Math.min(100,progress))}%`;
}
function apiBase() {
  const value = apiInput.value.trim().replace(/\/$/, "");
  if (!/^https:\/\/[a-z0-9.-]+(?::\d+)?$/i.test(value)) throw new Error("Introduce la URL HTTPS válida de tu backend Render.");
  return value;
}
async function pollJob(id) {
  const base=apiBase();
  for (;;) {
    await new Promise(r=>setTimeout(r,2500));
    const response=await fetch(`${base}/api/jobs/${id}`);
    if(!response.ok) throw new Error(`No se pudo consultar el trabajo (${response.status}).`);
    const job=await response.json();
    setStatus(job.message || job.status, job.progress || 0);
    if(job.status==="completed") return;
    if(job.status==="failed") throw new Error(job.message || "Falló la generación.");
  }
}
$("generate").addEventListener("click", async()=>{
  $("generate").disabled=true;
  $("view").disabled=true;$("download").disabled=true;
  try {
    const base=apiBase();
    const latitude=Number($("lat").value), longitude=Number($("lon").value), zoom=Number($("zoom").value);
    if(!Number.isFinite(latitude)||latitude < -85.05112878||latitude>85.05112878) throw new Error("Latitud fuera del rango válido para Web Mercator.");
    if(!Number.isFinite(longitude)||longitude < -180||longitude>180) throw new Error("Longitud fuera del rango válido.");
    setStatus("Enviando solicitud…",1);
    const response=await fetch(`${base}/api/jobs`,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({latitude,longitude,zoom})});
    if(!response.ok) throw new Error(`El backend rechazó la solicitud (${response.status}): ${await response.text()}`);
    const data=await response.json();currentJob=data.id;
    await pollJob(currentJob);
    modelUrl=`${base}/api/jobs/${currentJob}/download`;
    $("view").disabled=false;$("download").disabled=false;
    $("viewState").textContent="GLB READY";
  } catch(err) { setStatus(err.message,100); }
  finally { $("generate").disabled=false; }
});
$("view").addEventListener("click", async()=>{
  if(!modelUrl)return;
  try {
    setStatus("Cargando modelo en el viewport…");
    const response=await fetch(modelUrl);
    if(!response.ok)throw new Error(`Descarga del GLB falló (${response.status})`);
    const blob=await response.blob();
    if(blob.size<1024)throw new Error("El GLB recibido está vacío o incompleto.");
    const objectUrl=URL.createObjectURL(blob);
    new GLTFLoader().load(objectUrl,gltf=>{
      const old=scene.getObjectByName("loaded-model");
      if(old)scene.remove(old);
      const model=gltf.scene;model.name="loaded-model";scene.add(model);
      const box=new THREE.Box3().setFromObject(model);
      const center=box.getCenter(new THREE.Vector3()), size=box.getSize(new THREE.Vector3());
      model.position.sub(center);
      const maxDim=Math.max(size.x,size.y,size.z,1);
      camera.position.set(maxDim*1.35,-maxDim*1.7,maxDim*1.15);
      controls.target.set(0,0,0);controls.update();
      $("viewState").textContent="MODEL LOADED";
      setStatus(`Modelo cargado · ${(blob.size/1048576).toFixed(2)} MiB`,100);
      URL.revokeObjectURL(objectUrl);
    },undefined,e=>{URL.revokeObjectURL(objectUrl);setStatus("Error al interpretar GLB: "+e.message,100)});
  } catch(err){setStatus(err.message,100)}
});
$("download").addEventListener("click",()=>{
  if(!modelUrl)return;
  const a=document.createElement("a");a.href=modelUrl;a.download="spawnfile_overture_terrain.glb";document.body.appendChild(a);a.click();a.remove();
});
