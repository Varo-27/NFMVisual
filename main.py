from pathlib import Path
import re
import time
import torch
import whisperx
import yt_dlp
from whisperx.diarize import DiarizationPipeline

# ==========================================
# CONFIGURACIÓN
# ==========================================
# ⚠️ REEMPLAZA ESTO CON TU TOKEN REAL DE HUGGING FACE
HF_TOKEN = "" 

# URL de prueba
URL_AUDIO = "https://www.youtube.com/watch?v=CVFH-x7XZoM" 

# Directorios de trabajo
OUTPUT_DIR = Path("outputs")
DOWNLOAD_DIR = Path("downloads")
OUTPUT_DIR.mkdir(exist_ok=True)
DOWNLOAD_DIR.mkdir(exist_ok=True)


# ==========================================
# 1. OBTENER TÍTULO Y DESCARGAR AUDIO
# ==========================================
def limpiar_nombre_archivo(titulo: str) -> str:
    """Convierte un título en un nombre de archivo seguro en minúsculas con guiones bajos."""
    titulo = titulo.lower()
    # Elimina caracteres especiales no deseados para nombres de ficheros
    titulo = re.sub(r'[^\w\s-]', '', titulo)
    # Reemplaza espacios y guiones múltiples por un único guion bajo
    return re.sub(r'[\s_-]+', '_', titulo).strip('_')


def obtener_info_y_descargar(url: str, download_dir: Path) -> tuple[str, str]:
    # Extraer metadatos primero para sacar el título real del vídeo
    with yt_dlp.YoutubeDL({'quiet': True}) as ydl:
        info = ydl.extract_info(url, download=False)
        titulo_original = info.get('title', 'audio_desconocido')
    
    nombre_base = limpiar_nombre_archivo(titulo_original)
    audio_path = download_dir / f"{nombre_base}.wav"
    
    # Comprobar si ya existe localmente para reutilizarlo
    if audio_path.exists():
        print(f"♻️ Audio local encontrado. Reutilizando: {audio_path.name}")
        return str(audio_path.resolve()), nombre_base
    
    print(f"📥 Descargando audio: '{titulo_original}'...")
    output_template = str(download_dir / nombre_base)
    
    ydl_opts = {
        'format': 'bestaudio/best',
        'postprocessors': [{
            'key': 'FFmpegExtractAudio',
            'preferredcodec': 'wav',
            'preferredquality': '192',
        }],
        'outtmpl': output_template,
        'quiet': True,
    }
    
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        ydl.download([url])
        
    print(f"✅ Descarga completada: {audio_path.name}")
    return str(audio_path.resolve()), nombre_base


# ==========================================
# 2. PROCESAMIENTO (WhisperX Medium + Diarización)
# ==========================================
def procesar_audio(
    audio_file: str, 
    hf_token: str, 
    device: str = "cuda", 
    batch_size: int = 24
) -> tuple[dict, dict[str, float]]:
    compute_type = "float16"
    tiempos = {}

    # --- PASO 1: Carga de modelo y audio ---
    t0 = time.perf_counter()
    print("🚀 [1/4] Cargando modelo WhisperX (medium)...")
    model = whisperx.load_model("medium", device, compute_type=compute_type)
    
    print("🎧 Cargando archivo de audio en memoria...")
    audio = whisperx.load_audio(audio_file)
    tiempos["1. Carga modelo y audio"] = time.perf_counter() - t0
    
    # --- PASO 2: Transcripción ---
    t0 = time.perf_counter()
    print("✍️ [2/4] Transcribiendo contenido...")
    result = model.transcribe(audio, batch_size=batch_size)
    torch.cuda.empty_cache()
    tiempos["2. Transcripción"] = time.perf_counter() - t0

    # --- PASO 3: Alineación fonética ---
    # t0 = time.perf_counter()
    # print("⏱️ [3/4] Realizando alineación fonética...")
    # model_a, metadata = whisperx.load_align_model(language_code=result["language"], device=device)
    # result = whisperx.align(result["segments"], model_a, metadata, audio, device, return_char_alignments=False)
    # tiempos["3. Alineación fonética"] = time.perf_counter() - t0

    # --- PASO 4: Diarización y vinculación ---
    t0 = time.perf_counter()
    print("👥 [4/4] Ejecutando diarización de hablantes (PyAnnote)...")
    diarize_model = DiarizationPipeline(token=hf_token, device=device)
    diarize_segments = diarize_model(audio)
    
    print("🔗 Vinculando locutores...")
    result_final = whisperx.assign_word_speakers(diarize_segments, result)
    tiempos["4. Diarización y asignación"] = time.perf_counter() - t0
    
    return result_final, tiempos


# ==========================================
# 3. EXPORTACIÓN A FORMATOS ESTÁNDAR
# ==========================================
def exportar_resultados(resultado_final: dict, nombre_base: str, output_dir: Path):
    import json
    
    ruta_json = output_dir / f"{nombre_base}.json"
    ruta_md = output_dir / f"{nombre_base}.md"
    
    # Guardar JSON estructurado
    with open(ruta_json, "w", encoding="utf-8") as f:
        json.dump(resultado_final, f, ensure_ascii=False, indent=4)
        
    # Guardar Markdown limpio legible
    with open(ruta_md, "w", encoding="utf-8") as f:
        f.write(f"# Transcripción: {nombre_base}\n\n")
        
        for segment in resultado_final.get("segments", []):
            locutor = segment.get("speaker", "DESCONOCIDO")
            inicio = segment["start"]
            fin = segment["end"]
            texto = segment["text"].strip()
            
            tiempo_str = f"[{int(inicio // 60):02d}:{int(inicio % 60):02d} - {int(fin // 60):02d}:{int(fin % 60):02d}]"
            f.write(f"**{tiempo_str} {locutor}:** {texto}\n\n")

    print(f"\n💾 Archivos guardados con éxito en la carpeta '{output_dir}/':")
    print(f"   • {ruta_json.name}")
    print(f"   • {ruta_md.name}")


# ==========================================
# BLOQUE PRINCIPAL (MAIN)
# ==========================================
if __name__ == "__main__":
    # Activar optimización TF32 para limpiar avisos de consola y acelerar la RTX 3060
    torch.backends.cuda.matmul.allow_tf32 = True
    torch.backends.cudnn.allow_tf32 = True
    
    print("--- INICIANDO PIPELINE DE AUDIO ---")
    
    device = "cuda" if torch.cuda.is_available() else "cpu"
    print(f"💻 Dispositivo: {device.upper()} ({torch.cuda.get_device_name(0) if device == 'cuda' else 'CPU'})")

    try:
        # Paso 1: Obtener título del vídeo, formatearlo y descargar/reutilizar el WAV
        archivo_wav, nombre_archivo_base = obtener_info_y_descargar(URL_AUDIO, DOWNLOAD_DIR)

        # Paso 2: Transcribir, alinear y diarizar (recogiendo métricas de tiempo)
        resultado, tiempos_ejecucion = procesar_audio(archivo_wav, HF_TOKEN, device=device)

        # Paso 3: Exportar directamente a ficheros
        exportar_resultados(resultado, nombre_archivo_base, OUTPUT_DIR)
        
        # Paso 4: Resumen de tiempos por pantalla
        print("\n" + "="*45)
        print("⏱️  RESUMEN DE TIEMPOS DE PROCESAMIENTO")
        print("="*45)
        for paso, duracion in tiempos_ejecucion.items():
            print(f"  {paso:<30}: {duracion:>7.2f} s")
        print("-" * 45)
        print(f"  {'TIEMPO TOTAL GPU/IA':<30}: {sum(tiempos_ejecucion.values()):>7.2f} s")
        print("="*45)

        print("\n✨ ¡Proceso finalizado por completo!")

    except Exception as e:
        print(f"\n❌ Ocurrió un error durante la ejecución: {e}")