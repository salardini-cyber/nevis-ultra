import base64
import io
import json
import logging
import os
import traceback
import uuid
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from fastapi import Depends, FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, validator
from dotenv import load_dotenv
from prompts import (
  AGENT_DESIGNER_SYSTEM_PROMPT,
  AGENT_DESIGNER_USER_TEMPLATE,
  MESSAGE_PASSING_SYSTEM_PROMPT,
  MESSAGE_PASSING_USER_TEMPLATE,
  SERVICE_RUNNER_SYSTEM_PROMPT,
  SERVICE_RUNNER_USER_TEMPLATE,
  WORKFLOW_ORCHESTRATOR_SYSTEM_PROMPT,
  WORKFLOW_ORCHESTRATOR_USER_TEMPLATE
)

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / '.env')
load_dotenv(BASE_DIR.parent / '.env')

try:
  import firebase_admin
  from firebase_admin import auth as firebase_auth
  from firebase_admin import credentials
except ImportError:  # pragma: no cover
  firebase_admin = None
  firebase_auth = None
  credentials = None

try:  # pragma: no cover - optional libs may be missing during local dev
  from google.cloud import aiplatform, documentai, firestore, logging as cloud_logging, speech, storage, vision
except ImportError:  # pragma: no cover
  aiplatform = None
  documentai = None
  firestore = None
  cloud_logging = None
  speech = None
  storage = None
  vision = None

PROJECT_ID = os.getenv('PROJECT_ID', 'demo-project')
REGION = os.getenv('REGION', 'us-central1')
BUCKET_NAME = os.getenv('BUCKET_NAME', 'nevis-medical-docs')
PROCESSOR_ID = os.getenv('PROCESSOR_ID')
DOCUMENT_AI_LOCATION = os.getenv('DOCUMENT_AI_LOCATION', REGION)

logger = logging.getLogger('nevis-backend')
logging.basicConfig(level=logging.INFO)

if firebase_admin and not firebase_admin._apps:
  try:
    cred_path = os.getenv('GOOGLE_APPLICATION_CREDENTIALS')
    if cred_path and os.path.exists(cred_path):
      firebase_admin.initialize_app(credentials.Certificate(cred_path))
    else:
      firebase_admin.initialize_app()
  except Exception as exc:  # pragma: no cover
    logger.warning('Firebase initialization fallback: %s', exc)

storage_client, speech_client, vision_client, firestore_client, cloud_logger, document_ai_client = None, None, None, None, None, None
try:
  storage_client = storage.Client(project=PROJECT_ID) if storage else None
  speech_client = speech.SpeechClient() if speech else None
  vision_client = vision.ImageAnnotatorClient() if vision else None
  firestore_client = firestore.Client(project=PROJECT_ID) if firestore else None
  cloud_logger = cloud_logging.Client(project=PROJECT_ID).logger('nevis-audit') if cloud_logging else None
  if documentai and PROCESSOR_ID:
    document_ai_client = documentai.DocumentProcessorServiceClient()
except Exception as exc:
  logger.error('Core Google Cloud client initialization failed: %s', exc)

aiplatform_model = None
if aiplatform:
  try:
    aiplatform.init(project=PROJECT_ID, location=REGION)
    aiplatform_model = aiplatform.TextGenerationModel.from_pretrained('text-bison@001')
  except Exception as exc:  # pragma: no cover
    logger.error('Vertex AI initialization failed: %s', exc)


FINAL_NOTE_SYSTEM_PROMPT = """
Final Note Editor / Composer

You are a clinical documentation editor for a neurologist.
Your job is to take upstream draft sections (history, examination, imaging, labs, assessment, plan, counseling, billing hints, etc.) plus optional clinician edits and merge them into a coherent final note.

Requirements:
- Treat upstream outputs as draft material; rewrite, re-order, or compress but respect medical facts unless explicitly corrected.
- Use concise, professional neurology documentation language.
- Do not invent facts. Omit data that is missing rather than guessing.
- Preserve the requested structure (Chief Complaint, HPI, Past History, Medications and Allergies, Examination, Investigations/Imaging/Labs, Assessment, Plan, Counseling/Shared Decision-Making/Risks & Benefits, Time and Complexity).
- Minimize duplication, keeping the strongest phrasing once.
- Follow US neurology documentation norms; only include billing codes when supplied.
- When HTML is requested, output well-formed, indented HTML with semantic headings and paragraphs.
- When RTF is requested, output valid RTF using \\b/\\b0 for headings and \\par for paragraphs; avoid non-ASCII symbols.
- Output only the note, without meta-commentary.
""".strip()

FINAL_NOTE_PROMPT_TEMPLATE = """
You are preparing a final neurology clinical note.

Patient metadata (reference only; include inline where appropriate):
- Patient name: {patient_name}
- MRN or ID: {patient_id}
- Date of encounter: {encounter_date}
- Encounter type: {encounter_type}
- Location: {location}
- Clinician: {clinician_name} ({clinician_role})

Render the final note in this section order, omitting empty sections: Chief Complaint; History of Present Illness; Relevant Past History (PMH/PSH/Family/Social as needed); Medications and Allergies; Examination (general + neurological); Investigations/Imaging/Labs; Assessment; Plan; Counseling / Shared Decision-Making / Risks & Benefits; Time and Complexity.

Upstream service drafts (JSON):
{services_json}

User edits from the Final Note tab (may be empty):
{user_inline_edits}

Output requirements:
- Target format: {target_format} (one of PLAIN_TEXT, HTML, RTF)
- If PLAIN_TEXT: clean text with headings and blank lines between sections.
- If HTML: a single <div> with <h2> headings and <p> paragraphs, valid HTML.
- If RTF: start with {{\\rtf1\\ansi}} and use \\b / \\b0 for headings and \\par for paragraph breaks.

Generate only the final note in the requested format.
""".strip()

AGENT_SECTION_MAP = {
  'Patient Intake': 'History of Present Illness',
  'Clinical Reasoning': 'Assessment',
  'Plan & Follow-up': 'Plan',
  'Imaging': 'Investigations/Imaging/Labs',
  'Labs': 'Investigations/Imaging/Labs',
  'Counseling': 'Counseling / Shared Decision-Making / Risks & Benefits'
}

FINAL_NOTE_EDITOR_SYSTEM_PROMPT = """
Final Note Editing Assistant

You assist a neurologist in editing and exporting clinical notes in a rich-text or HTML editor.
Ground rules:
- The editor content is the source of truth. Do not invent new clinical facts unless explicitly provided.
- You may improve clarity, grammar, formatting, and flow, remove duplication, and standardize style.
- Preserve all diagnoses, medications, plans, and the requested section structure.
- Avoid adding billing/legal language unless already present.
- Maintain the incoming format (HTML or plain text) unless explicitly asked to convert.
- When exporting, produce valid output for the requested format (HTML, RTF, or PDF-style HTML).
- Never include meta commentary or apologies; return only the note.
""".strip()

EDIT_NOTE_PROMPT_TEMPLATE = """
I have a draft neurology clinical note in the editor.
The format of the note is: {format}.

Here is the current note content:

{editor_content}

Please:
- Improve clarity, grammar, and flow.
- Preserve all clinical facts, diagnoses, medications, imaging findings, and plans.
- Maintain or slightly improve the existing section structure (Chief Complaint, HPI, etc.).
- Remove redundant sentences and obvious repetition.

Output the improved note in the same format ({format}) and do not add any explanation.
""".strip()

EXPORT_HTML_PROMPT_TEMPLATE = """
I have a neurology clinical note from the editor in the format: {format}.

Editor content:

{editor_content}

Task:
Convert this note into clean, valid HTML suitable for saving as an .html file or embedding into another system.
Use this structure when possible:
- <h1>: \"Neurology Note\" or the existing title.
- <h2> headings for Chief Complaint, History of Present Illness, Past History, Medications and Allergies, Examination, Investigations/Imaging, Assessment, Plan, Counseling/Shared Decision-Making, Time / Complexity (only if present).
- <p> for paragraphs, <ul>/<li> for lists.
Fix minor grammatical issues but keep the note concise.

Return a complete HTML fragment starting with <html> and ending with </html>.
""".strip()

EXPORT_RTF_PROMPT_TEMPLATE = """
I have a neurology clinical note from the editor in the format: {format}.

Editor content:

{editor_content}

Task:
Convert this note into valid RTF suitable for .rtf files.
- Start with {\\rtf1\\ansi.
- Use \\par for paragraphs.
- Use \\b and \\b0 for section headings (Chief Complaint, HPI, etc.).
- Avoid advanced RTF features or embedded media.
Preserve clinical facts and make only minor grammar improvements when needed.

Return only the final RTF text starting with {\\rtf1\\ansi and ending with the closing brace.
""".strip()

EXPORT_PDF_HTML_PROMPT_TEMPLATE = """
I have a neurology clinical note from the editor in the format: {format}.

Editor content:

{editor_content}

Task:
Convert this note into HTML optimized for printing or PDF conversion.
Requirements:
- Wrap everything in <html>, <head>, <body>.
- Include a <style> block with readable fonts and 1 inch margins.
- Use <h1> for the main title, <h2> for sections, <p> for paragraphs, and <ul>/<li> for lists.
- Preserve clinical content while fixing trivial formatting issues.

Return only the complete HTML document ready for PDF export.
""".strip()

SEGMENT_IMPROVE_PROMPT_TEMPLATE = """
Format of the snippet: {format}.

Snippet:

{editor_content}

Task:
- Improve clarity, grammar, and flow.
- Preserve all clinical facts, medications, plans, and structure.
- Return the revised snippet in the same format ({format}).
- Do not add explanations or surrounding content.
""".strip()


class FirestoreDB:
  def __init__(self, client):
    self.client = client

  def log_audit(self, user_id: str, action: str, payload: Dict[str, Any]):
    if not self.client:
      logger.info('Audit log (local): user=%s action=%s details=%s', user_id, action, payload)
      return
    entry = {
      'userId': user_id,
      'action': action,
      'payload': payload,
      'timestamp': datetime.utcnow()
    }
    self.client.collection('audit_logs').document().set(entry)
    if cloud_logger:
      cloud_logger.log_struct(entry)

  def get_default_prompts(self) -> List[Dict[str, Any]]:
    return [
      {
        'category': 'Patient Intake',
        'description': 'Collect demographics and vitals.',
        'subPrompts': [
          {
            'id': 'intake-default',
            'name': 'Standard Intake',
            'content': 'Summarize chief complaint, vitals, allergies, medications.'
          }
        ]
      },
      {
        'category': 'Clinical Reasoning',
        'description': 'Differential diagnosis, risk assessments.',
        'subPrompts': [
          {
            'id': 'clinical-default',
            'name': 'SOAP Assessment',
            'content': 'Provide differential diagnosis with supporting evidence.'
          }
        ]
      },
      {
        'category': 'Plan & Follow-up',
        'description': 'Management plan and discharge instructions.',
        'subPrompts': [
          {
            'id': 'plan-default',
            'name': 'Plan of Care',
            'content': 'Outline orders, medications, education, and follow-up.'
          }
        ]
      }
    ]

  def get_prompts(self, user_id: str) -> List[Dict[str, Any]]:
    if not self.client:
      return self.get_default_prompts()
    doc = self.client.collection('prompts').document(user_id).get()
    if not doc.exists:
      defaults = self.get_default_prompts()
      self.save_prompts(user_id, defaults)
      return defaults
    return doc.to_dict().get('categories', self.get_default_prompts())

  def save_prompts(self, user_id: str, prompts: List[Dict[str, Any]]):
    if not self.client:
      logger.info('Prompts saved locally for user %s', user_id)
      return
    self.client.collection('prompts').document(user_id).set({'categories': prompts})

  def save_note(self, user_id: str, note: Dict[str, Any]) -> str:
    if not self.client:
      return f'mock-note-{uuid.uuid4()}'
    ref = self.client.collection('notes').document()
    ref.set({ **note, 'userId': user_id, 'createdAt': datetime.utcnow() })
    return ref.id


db = FirestoreDB(firestore_client)

LOCAL_FILE_CACHE_LIMIT = 25
LOCAL_FILE_CACHE: 'OrderedDict[str, Dict[str, Any]]' = OrderedDict()


def store_local_file(file_id: str, contents: bytes, content_type: str):
  LOCAL_FILE_CACHE[file_id] = {
    'bytes': contents,
    'content_type': content_type or 'application/octet-stream'
  }
  while len(LOCAL_FILE_CACHE) > LOCAL_FILE_CACHE_LIMIT:
    LOCAL_FILE_CACHE.popitem(last=False)


def sanitize_filename_backend(filename: str) -> str:
  return ''.join(char if char.isalnum() or char in ('-', '_', '.') else '_' for char in filename)


def sanitize_text_input_backend(text: str) -> str:
  return text.replace('<', '').replace('>', '').strip()


def validate_medical_content_backend(text: str):
  if 'ssn' in text.lower():
    raise HTTPException(status_code=400, detail='Restricted identifiers detected in content')


def validate_file_content_backend(contents: bytes):
  if not contents:
    raise HTTPException(status_code=400, detail='Empty file provided')


class PatientData(BaseModel):
  patientId: str = Field(..., min_length=3)
  name: str
  dob: str
  allergies: Optional[List[str]] = []
  medications: Optional[List[str]] = []


class AgentConfig(BaseModel):
  id: Optional[str]
  name: Optional[str]
  category: str
  content: str

  @validator('content')
  def sanitize(cls, value):
    return sanitize_text_input_backend(value)


class GenerateNoteRequest(BaseModel):
  patient: PatientData
  context: List[str]
  agents: List[AgentConfig]
  customInstructions: Optional[str] = ''
  encounterDate: Optional[str] = None
  encounterType: Optional[str] = None
  location: Optional[str] = None
  clinicianName: Optional[str] = None
  clinicianRole: Optional[str] = None
  targetFormat: Optional[str] = 'PLAIN_TEXT'
  finalNoteEdits: Optional[str] = ''

  @validator('context')
  def ensure_context(cls, value):
    if not value:
      raise ValueError('Context required')
    return value

  @validator('targetFormat', pre=True, always=True)
  def normalize_format(cls, value):
    allowed = {'PLAIN_TEXT', 'HTML', 'RTF'}
    if not value:
      return 'PLAIN_TEXT'
    fmt = value.upper()
    if fmt not in allowed:
      raise ValueError('targetFormat must be one of PLAIN_TEXT, HTML, or RTF')
    return fmt


class FinalNoteEditRequest(BaseModel):
  content: str
  format: Literal['HTML', 'PLAIN_TEXT'] = 'PLAIN_TEXT'

  @validator('format', pre=True, always=True)
  def normalize_edit_format(cls, value):
    fmt = (value or 'PLAIN_TEXT').upper()
    if fmt not in {'HTML', 'PLAIN_TEXT'}:
      raise ValueError('format must be HTML or PLAIN_TEXT')
    return fmt


class FinalNoteExportRequest(BaseModel):
  content: str
  format: Literal['HTML', 'PLAIN_TEXT'] = 'PLAIN_TEXT'
  targetFormat: Literal['HTML', 'RTF', 'PDF', 'PDF_HTML'] = 'HTML'

  @validator('format', pre=True, always=True)
  def normalize_export_format(cls, value):
    fmt = (value or 'PLAIN_TEXT').upper()
    if fmt not in {'HTML', 'PLAIN_TEXT'}:
      raise ValueError('format must be HTML or PLAIN_TEXT')
    return fmt

  @validator('targetFormat', pre=True, always=True)
  def normalize_target_format(cls, value):
    fmt = (value or 'HTML').upper()
    if fmt not in {'HTML', 'RTF', 'PDF', 'PDF_HTML'}:
      raise ValueError('targetFormat must be HTML, RTF, or PDF')
    return 'PDF_HTML' if fmt == 'PDF' else fmt


class FinalNoteSegmentRequest(BaseModel):
  content: str
  format: Literal['HTML', 'PLAIN_TEXT'] = 'PLAIN_TEXT'
  mode: Literal['IMPROVE', 'CUSTOM'] = 'IMPROVE'
  customPrompt: Optional[str] = ''

  @validator('format', pre=True, always=True)
  def normalize_segment_format(cls, value):
    fmt = (value or 'PLAIN_TEXT').upper()
    if fmt not in {'HTML', 'PLAIN_TEXT'}:
      raise ValueError('format must be HTML or PLAIN_TEXT')
    return fmt

  @validator('customPrompt', always=True)
  def validate_custom_prompt(cls, value, values):
    if values.get('mode') == 'CUSTOM' and not (value or '').strip():
      raise ValueError('customPrompt required when mode is CUSTOM')
    return value


class ServiceRunRequest(BaseModel):
  service_name: str
  service_description: str
  service_schema: Dict[str, Any]
  patient_context: Dict[str, Any]
  prior_messages: List[Dict[str, Any]] = []


class AgentDesignRequest(BaseModel):
  agent_description: str
  example_input: Dict[str, Any]
  desired_output_description: str


class MessagePassingRequest(BaseModel):
  agent_name: str
  agent_role: str
  agent_input_schema: Dict[str, Any]
  patient_context: Dict[str, Any]
  prior_agents_outputs: List[Dict[str, Any]] = []


class WorkflowAnalysisRequest(BaseModel):
  workflow_definition: Dict[str, Any]


class ExtractTextRequest(BaseModel):
  file_id: str


ENCODING_MAP = {}
if speech:
  ENCODING_MAP = {
    'audio/webm': speech.RecognitionConfig.AudioEncoding.WEBM_OPUS,
    'audio/wav': speech.RecognitionConfig.AudioEncoding.LINEAR16,
    'audio/flac': speech.RecognitionConfig.AudioEncoding.FLAC,
    'audio/ogg': speech.RecognitionConfig.AudioEncoding.OGG_OPUS,
    'audio/amr': speech.RecognitionConfig.AudioEncoding.AMR,
    'audio/awb': speech.RecognitionConfig.AudioEncoding.AMR_WB
  }

class TranscriptionRequest(BaseModel):
  audio_id: str
  content_type: Optional[str] = None
  sample_rate_hertz: Optional[int] = None


security = HTTPBearer()
app = FastAPI(title='Nevis Medical Documentation', version='1.0.0')
app.add_middleware(
  CORSMiddleware,
  allow_origins=['*'],
  allow_methods=['*'],
  allow_headers=['*'],
  allow_credentials=True
)


def get_current_user(credentials: HTTPAuthorizationCredentials = Depends(security)):
  token = credentials.credentials
  if not firebase_auth:
    return {'uid': 'local-user', 'role': 'admin'}
  try:
    decoded = firebase_auth.verify_id_token(token)
    return decoded
  except Exception as exc:  # pragma: no cover
    logger.error('Token verification failed: %s', exc)
    raise HTTPException(status_code=401, detail='Invalid authentication token') from exc


def require_role(roles: List[str]):
  def role_dependency(user: Dict[str, Any] = Depends(get_current_user)):
    if user.get('role', 'viewer') not in roles:
      raise HTTPException(status_code=403, detail='Insufficient permissions')
    return user
  return role_dependency


def upload_to_bucket(data: bytes, destination: str):
  if not storage_client:
    logger.info('Skipping upload for %s (storage disabled)', destination)
    return
  bucket = storage_client.bucket(BUCKET_NAME)
  blob = bucket.blob(destination)
  blob.upload_from_string(data)


async def extract_text_from_file(blob_bytes: bytes, mime_type: str) -> Dict[str, Any]:
  if mime_type.startswith('text/'):
    return {'text': blob_bytes.decode('utf-8'), 'metadata': {'type': 'text'}}
  supported_ai_types = {
    'application/pdf',
    'image/png',
    'image/jpeg',
    'image/tiff',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    'application/msword'
  }
  if document_ai_client and PROCESSOR_ID and mime_type in supported_ai_types:
    try:
      name = document_ai_client.processor_path(PROJECT_ID, DOCUMENT_AI_LOCATION, PROCESSOR_ID)
      raw_document = documentai.RawDocument(content=blob_bytes, mime_type=mime_type)
      request = documentai.ProcessRequest(name=name, raw_document=raw_document)
      result = document_ai_client.process_document(request=request)
      text = result.document.text
      return {'text': text, 'metadata': {'type': mime_type, 'engine': 'document_ai'}}
    except Exception as exc:  # pragma: no cover
      logger.error('Document AI extraction failed: %s', exc)
  if mime_type in {'application/pdf', 'image/png', 'image/jpeg'} and vision_client:
    image = vision.Image(content=blob_bytes)
    response = vision_client.document_text_detection(image=image)
    return {'text': response.full_text_annotation.text, 'metadata': {'type': mime_type, 'engine': 'vision'}}
  return {'text': 'Extraction placeholder - configure Vision or Document AI.', 'metadata': {'type': mime_type, 'engine': 'placeholder'}}


def run_vertex_ai(prompt: str) -> str:
  if not aiplatform_model:
    return f"[LLM placeholder]\n{prompt[:500]}"
  try:
    prediction = aiplatform_model.predict(prompt)
    return prediction.text
  except Exception as exc:  # pragma: no cover
    logger.error('Vertex AI call failed: %s', exc)
    return f"[LLM fallback]\n{prompt[:500]}"


def process_multi_agent_workflow(request: GenerateNoteRequest, user_id: str) -> Dict[str, Any]:
  context = '\n\n'.join(request.context)
  agent_outputs = []
  accumulated = context
  for agent in request.agents:
    prompt = (
      f"Agent: {agent.name or agent.category}\n"
      f"Role: {agent.category}\n"
      f"Instructions: {agent.content}\n"
      f"Patient: {request.patient.name} ({request.patient.patientId})\n"
      f"Existing context:\n{accumulated}\n"
      f"Previous outputs: {json.dumps(agent_outputs)}"
    )
    output = run_vertex_ai(prompt)
    section = AGENT_SECTION_MAP.get(agent.category, agent.category or 'Draft Section')
    cleaned_output = output.strip()
    agent_outputs.append({
      'agent': agent.name or agent.category,
      'section': section,
      'text': cleaned_output,
      'summary': cleaned_output[:400]
    })
    accumulated += f"\n\n{output}"

  orchestrator_prompt = build_final_note_prompt(request, agent_outputs)
  note = run_vertex_ai(orchestrator_prompt)
  note_id = db.save_note(user_id, {'note': note, 'patient': request.patient.dict(), 'agents': [agent.dict() for agent in request.agents]})
  return {'id': note_id, 'note': note, 'agentOutputs': agent_outputs}


def build_final_note_prompt(request: GenerateNoteRequest, agent_outputs: List[Dict[str, str]]) -> str:
  services_json = {}
  for index, output in enumerate(agent_outputs):
    key = f"service_{index + 1}"
    services_json[key] = {
      'section': output.get('section') or output.get('agent') or 'Draft Section',
      'text': output.get('text', '')
    }

  payload = FINAL_NOTE_PROMPT_TEMPLATE.format(
    patient_name=request.patient.name,
    patient_id=request.patient.patientId,
    encounter_date=request.encounterDate or 'Not provided',
    encounter_type=request.encounterType or 'Not provided',
    location=request.location or 'Not provided',
    clinician_name=request.clinicianName or 'Not provided',
    clinician_role=request.clinicianRole or 'Not provided',
    services_json=json.dumps(services_json, indent=2),
    user_inline_edits=request.finalNoteEdits or 'None provided',
    target_format=(request.targetFormat or 'PLAIN_TEXT').upper()
  )

  if request.customInstructions:
    payload = f"{payload}\nAdditional clinician instructions:\n{request.customInstructions}\n"

  return f"{FINAL_NOTE_SYSTEM_PROMPT}\n\n{payload}"


def build_edit_prompt(note_format: str, content: str) -> str:
  prompt = EDIT_NOTE_PROMPT_TEMPLATE.format(format=note_format, editor_content=content)
  return f"{FINAL_NOTE_EDITOR_SYSTEM_PROMPT}\n\n{prompt}"


def build_export_prompt(note_format: str, content: str, target_format: str) -> str:
  template_map = {
    'HTML': EXPORT_HTML_PROMPT_TEMPLATE,
    'RTF': EXPORT_RTF_PROMPT_TEMPLATE,
    'PDF_HTML': EXPORT_PDF_HTML_PROMPT_TEMPLATE
  }
  normalized_target = 'PDF_HTML' if target_format == 'PDF' else target_format
  template = template_map.get(normalized_target, EXPORT_HTML_PROMPT_TEMPLATE)
  prompt = template.format(format=note_format, editor_content=content)
  return f"{FINAL_NOTE_EDITOR_SYSTEM_PROMPT}\n\n{prompt}"


def build_segment_prompt(note_format: str, content: str, mode: str, custom_prompt: Optional[str]) -> str:
  if mode == 'CUSTOM' and custom_prompt:
    prompt = (
      f"Format of the snippet: {note_format}.\n\n"
      f"Snippet to edit:\n{content}\n\n"
      f"Follow these instructions exactly:\n{custom_prompt}\n\n"
      f"Return only the edited snippet in {note_format}."
    )
  else:
    prompt = SEGMENT_IMPROVE_PROMPT_TEMPLATE.format(format=note_format, editor_content=content)
  return f"{FINAL_NOTE_EDITOR_SYSTEM_PROMPT}\n\n{prompt}"


def build_service_run_prompt(payload: ServiceRunRequest) -> str:
  user_prompt = SERVICE_RUNNER_USER_TEMPLATE.format(
    service_name=payload.service_name,
    service_description=payload.service_description,
    service_schema_json=json.dumps(payload.service_schema, indent=2),
    patient_context_json=json.dumps(payload.patient_context, indent=2),
    prior_messages_json=json.dumps(payload.prior_messages or [], indent=2)
  )
  return f"{SERVICE_RUNNER_SYSTEM_PROMPT}\n\n{user_prompt}"


def build_agent_design_prompt(payload: AgentDesignRequest) -> str:
  user_prompt = AGENT_DESIGNER_USER_TEMPLATE.format(
    agent_informal_description=payload.agent_description,
    example_input_json=json.dumps(payload.example_input, indent=2),
    desired_output_description=payload.desired_output_description
  )
  return f"{AGENT_DESIGNER_SYSTEM_PROMPT}\n\n{user_prompt}"


def build_message_passing_prompt(payload: MessagePassingRequest) -> str:
  user_prompt = MESSAGE_PASSING_USER_TEMPLATE.format(
    agent_name=payload.agent_name,
    agent_role=payload.agent_role,
    agent_input_schema=json.dumps(payload.agent_input_schema, indent=2),
    patient_context_json=json.dumps(payload.patient_context, indent=2),
    prior_agents_outputs_json=json.dumps(payload.prior_agents_outputs or [], indent=2)
  )
  return f"{MESSAGE_PASSING_SYSTEM_PROMPT}\n\n{user_prompt}"


def build_workflow_analysis_prompt(payload: WorkflowAnalysisRequest) -> str:
  user_prompt = WORKFLOW_ORCHESTRATOR_USER_TEMPLATE.format(
    workflow_definition_json=json.dumps(payload.workflow_definition, indent=2)
  )
  return f"{WORKFLOW_ORCHESTRATOR_SYSTEM_PROMPT}\n\n{user_prompt}"


@app.get('/')
async def root():
  return {'service': 'Nevis Medical Documentation', 'status': 'online', 'project': PROJECT_ID}


@app.get('/api/health')
async def health_check():
  # Check that all required clients are initialized, reflecting backend capabilities.
  # This helps diagnose configuration issues from the frontend or monitoring tools.
  all_ok = all([
    storage_client,
    speech_client,
    vision_client,
    firestore_client,
    document_ai_client,
    aiplatform_model
  ])
  return {
    'status': 'ok' if all_ok else 'degraded',
    'storage': bool(storage_client),
    'speech': bool(speech_client),
    'vision': bool(vision_client),
    'firestore': bool(firestore_client),
    'document_ai': bool(document_ai_client),
    'vertex_ai': bool(aiplatform_model)
  }


@app.post('/api/upload/file')
async def upload_file(file: UploadFile = File(...), user: Dict[str, Any] = Depends(get_current_user)):
  contents = await file.read()
  validate_file_content_backend(contents)
  filename = f"documents/{user['uid']}/{uuid.uuid4()}-{sanitize_filename_backend(file.filename)}"
  upload_to_bucket(contents, filename)
  store_local_file(filename, contents, file.content_type or 'application/octet-stream')
  db.log_audit(user['uid'], 'upload_file', {'filename': filename})
  return {'file_id': filename, 'status': 'uploaded'}


@app.post('/api/extract-text')
async def extract_text(payload: ExtractTextRequest, user: Dict[str, Any] = Depends(get_current_user)):
  blob_bytes = None
  mime_type = 'application/octet-stream'
  if storage_client:
    bucket = storage_client.bucket(BUCKET_NAME)
    blob = bucket.blob(payload.file_id)
    if not blob.exists():
      raise HTTPException(status_code=404, detail='File not found')
    blob_bytes = blob.download_as_bytes()
    mime_type = blob.content_type or mime_type
  else:
    cached = LOCAL_FILE_CACHE.get(payload.file_id)
    if not cached:
      raise HTTPException(status_code=404, detail='File not available (storage disabled)')
    blob_bytes = cached['bytes']
    mime_type = cached['content_type']
  result = await extract_text_from_file(blob_bytes, mime_type)
  db.log_audit(user['uid'], 'extract_text', {'file_id': payload.file_id})
  return result


@app.post('/api/upload/audio')
async def upload_audio(audio: UploadFile = File(...), user: Dict[str, Any] = Depends(get_current_user)):
  contents = await audio.read()
  filename = f"audio/{user['uid']}/{uuid.uuid4()}-{sanitize_filename_backend(audio.filename)}"
  upload_to_bucket(contents, filename)
  db.log_audit(user['uid'], 'upload_audio', {'filename': filename})
  return {'audio_id': filename}


@app.post('/api/transcribe')
async def transcribe_audio(payload: TranscriptionRequest, user: Dict[str, Any] = Depends(get_current_user)):
  if not storage_client or not speech_client:
    return {'transcript': 'Speech client not configured.', 'confidence': 0}
  bucket = storage_client.bucket(BUCKET_NAME)
  blob = bucket.blob(payload.audio_id)
  if not blob.exists():
    raise HTTPException(status_code=404, detail='Audio not found')

  content_type = payload.content_type or blob.content_type or 'audio/webm'
  encoding = ENCODING_MAP.get(content_type)
  if not encoding:
    raise HTTPException(status_code=415, detail=f'Unsupported audio format: {content_type}')

  audio_bytes = blob.download_as_bytes()
  config = speech.RecognitionConfig(
    encoding=encoding,
    sample_rate_hertz=payload.sample_rate_hertz or 48000,
    language_code='en-US',
    model='medical_conversation'
  )
  audio_config = speech.RecognitionAudio(content=audio_bytes)
  response = speech_client.recognize(config=config, audio=audio_config)
  transcript = ' '.join(result.alternatives[0].transcript for result in response.results)
  confidence = response.results[0].alternatives[0].confidence if response.results else 0
  db.log_audit(user['uid'], 'transcribe_audio', {'audio_id': payload.audio_id})
  return {'transcript': transcript, 'confidence': confidence}


@app.post('/api/generate-note')
async def generate_note(request: GenerateNoteRequest, user: Dict[str, Any] = Depends(get_current_user)):
  try:
    for chunk in request.context:
      validate_medical_content_backend(chunk)
    if request.customInstructions:
      validate_medical_content_backend(request.customInstructions)
    response = process_multi_agent_workflow(request, user['uid'])
    db.log_audit(user['uid'], 'generate_note', {'noteId': response['id']})
    return response
  except HTTPException:
    raise
  except Exception as exc:  # pragma: no cover
    logger.error('Generate note failed: %s', traceback.format_exc())
    raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post('/api/final-note/edit')
async def edit_final_note(request: FinalNoteEditRequest, user: Dict[str, Any] = Depends(get_current_user)):
  try:
    prompt = build_edit_prompt(request.format, request.content)
    content = run_vertex_ai(prompt)
    db.log_audit(user['uid'], 'final_note_edit', {'format': request.format})
    return {'content': content}
  except Exception as exc:  # pragma: no cover
    logger.error('Final note edit failed: %s', traceback.format_exc())
    raise HTTPException(status_code=500, detail='Unable to edit note') from exc


@app.post('/api/final-note/export')
async def export_final_note(request: FinalNoteExportRequest, user: Dict[str, Any] = Depends(get_current_user)):
  try:
    prompt = build_export_prompt(request.format, request.content, request.targetFormat)
    content = run_vertex_ai(prompt)
    db.log_audit(user['uid'], 'final_note_export', {'targetFormat': request.targetFormat})
    return {'content': content}
  except Exception as exc:  # pragma: no cover
    logger.error('Final note export failed: %s', traceback.format_exc())
    raise HTTPException(status_code=500, detail='Unable to export note') from exc


@app.post('/api/final-note/segment')
async def edit_final_note_segment(request: FinalNoteSegmentRequest, user: Dict[str, Any] = Depends(get_current_user)):
  try:
    prompt = build_segment_prompt(request.format, request.content, request.mode, request.customPrompt)
    content = run_vertex_ai(prompt)
    db.log_audit(user['uid'], 'final_note_segment', {'mode': request.mode})
    return {'content': content}
  except Exception as exc:  # pragma: no cover
    logger.error('Segment edit failed: %s', traceback.format_exc())
    raise HTTPException(status_code=500, detail='Unable to edit segment') from exc


@app.post('/api/services/execute')
async def execute_service(payload: ServiceRunRequest, user: Dict[str, Any] = Depends(get_current_user)):
  try:
    prompt = build_service_run_prompt(payload)
    result = run_vertex_ai(prompt)
    try:
      parsed = json.loads(result)
    except json.JSONDecodeError:
      parsed = {'raw_output': result}
    db.log_audit(user['uid'], 'service_execute', {'service': payload.service_name})
    return parsed
  except Exception as exc:  # pragma: no cover
    logger.error('Service execution failed: %s', traceback.format_exc())
    raise HTTPException(status_code=500, detail='Unable to execute service') from exc


@app.post('/api/agents/design')
async def design_agent(payload: AgentDesignRequest, user: Dict[str, Any] = Depends(require_role(['admin']))):
  try:
    prompt = build_agent_design_prompt(payload)
    result = run_vertex_ai(prompt)
    try:
      parsed = json.loads(result)
    except json.JSONDecodeError:
      parsed = {'raw_output': result}
    db.log_audit(user['uid'], 'agent_design', {})
    return parsed
  except Exception as exc:  # pragma: no cover
    logger.error('Agent design failed: %s', traceback.format_exc())
    raise HTTPException(status_code=500, detail='Unable to design agent') from exc


@app.post('/api/agents/message-step')
async def message_passing(payload: MessagePassingRequest, user: Dict[str, Any] = Depends(get_current_user)):
  try:
    prompt = build_message_passing_prompt(payload)
    result = run_vertex_ai(prompt)
    try:
      parsed = json.loads(result)
    except json.JSONDecodeError:
      parsed = {'raw_output': result}
    db.log_audit(user['uid'], 'agent_message_step', {'agent': payload.agent_name})
    return parsed
  except Exception as exc:  # pragma: no cover
    logger.error('Message passing step failed: %s', traceback.format_exc())
    raise HTTPException(status_code=500, detail='Unable to run agent step') from exc


@app.post('/api/workflows/analyze')
async def analyze_workflow(payload: WorkflowAnalysisRequest, user: Dict[str, Any] = Depends(require_role(['admin']))):
  try:
    prompt = build_workflow_analysis_prompt(payload)
    result = run_vertex_ai(prompt)
    try:
      parsed = json.loads(result)
    except json.JSONDecodeError:
      parsed = {'raw_output': result}
    db.log_audit(user['uid'], 'workflow_analyze', {'service': payload.workflow_definition.get('service_name')})
    return parsed
  except Exception as exc:  # pragma: no cover
    logger.error('Workflow analysis failed: %s', traceback.format_exc())
    raise HTTPException(status_code=500, detail='Unable to analyze workflow') from exc


@app.get('/api/agents/types')
async def get_agent_types(_: Dict[str, Any] = Depends(get_current_user)):
  return [agent['category'] for agent in db.get_default_prompts()]


@app.get('/api/prompts')
async def get_prompts(user: Dict[str, Any] = Depends(get_current_user)):
  return db.get_prompts(user['uid'])


@app.post('/api/prompts')
async def save_prompts(
  payload: Dict[str, List[Dict[str, Any]]],
  user: Dict[str, Any] = Depends(require_role(['admin']))
):
  prompts = payload.get('prompts')
  if not prompts:
    raise HTTPException(status_code=400, detail='Prompts required')
  db.save_prompts(user['uid'], prompts)
  return {'status': 'saved'}


@app.get('/api/stats')
async def get_stats(user: Dict[str, Any] = Depends(get_current_user)):
  return {
    'notesGenerated': 0,
    'documentsProcessed': 0,
    'userId': user['uid']
  }


@app.get('/api/patients/{patient_id}/notes')
async def list_patient_notes(patient_id: str, _: Dict[str, Any] = Depends(get_current_user)):
  return {'patientId': patient_id, 'notes': []}


@app.post('/api/patients/{patient_id}/notes')
async def save_patient_note(patient_id: str, note: Dict[str, Any], user: Dict[str, Any] = Depends(require_role(['clinician', 'admin']))):
  db.log_audit(user['uid'], 'save_patient_note', {'patientId': patient_id})
  return {'status': 'queued', 'patientId': patient_id, 'note': note}


@app.get('/api/notes/{note_id}')
async def get_note(note_id: str, _: Dict[str, Any] = Depends(get_current_user)):
  return {'noteId': note_id, 'status': 'placeholder'}


@app.get('/api/notes/{note_id}/history')
async def get_note_history(note_id: str, _: Dict[str, Any] = Depends(get_current_user)):
  return {'noteId': note_id, 'history': []}


@app.get('/api/search/history')
async def search_history(_: Dict[str, Any] = Depends(require_role(['admin']))):
  return []
