import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

const API = (import.meta.env.VITE_API_URL || 'http://127.0.0.1:8000').replace(/\/+$/, '');
const TOKEN_KEY = 'jobpilot_admin_token';
const CACHE_KEY = 'jobpilot_dashboard_cache_v1';
const SCORE_THRESHOLD = 6.0;
let _onUnauthorized: (() => void) | null = null;
let _onWakeStatus: ((msg: string) => void) | null = null;
let _wakePromise: Promise<boolean> | null = null;

const EMPTY_PROFILE_FORM: ProfileFormState = {
  full_name: '',
  email: '',
  phone: '',
  total_experience_years: '',
  notice_period: '',
  linkedin_url: '',
  portfolio_url: '',
  github_url: '',
  target_roles: '',
  excluded_roles: '',
  preferred_locations: '',
  salary_min_lpa: '',
  salary_max_lpa: '',
  skills: '',
  summary: '',
};

const clearAllBrowserSessionData = async (): Promise<void> => {
  // 1. Clear localStorage and sessionStorage
  try {
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(CACHE_KEY);
    localStorage.clear();
  } catch {
    // ignore storage errors
  }
  try {
    sessionStorage.clear();
  } catch {
    // ignore storage errors
  }

  // 2. Clear accessible cookies for current path and root path
  try {
    const cookies = document.cookie.split(';');
    const paths = ['/', window.location.pathname || '/'];
    for (const rawCookie of cookies) {
      const eqIdx = rawCookie.indexOf('=');
      const name = (eqIdx > -1 ? rawCookie.slice(0, eqIdx) : rawCookie).trim();
      if (!name) continue;
      for (const p of paths) {
        document.cookie = `${name}=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=${p}`;
      }
    }
  } catch {
    // ignore cookie errors
  }

  // 3. Clear Cache API entries
  try {
    if ('caches' in window) {
      const cacheNames = await caches.keys();
      await Promise.all(cacheNames.map((name) => caches.delete(name)));
    }
  } catch {
    // ignore Cache API errors
  }

  // 4. Delete IndexedDB databases
  try {
    if ('indexedDB' in window && typeof indexedDB.databases === 'function') {
      const dbs = await indexedDB.databases();
      await Promise.all(
        dbs.map(
          (db) =>
            new Promise<void>((resolve) => {
              if (!db.name) {
                resolve();
                return;
              }
              const req = indexedDB.deleteDatabase(db.name);
              req.onsuccess = () => resolve();
              req.onerror = () => resolve();
              req.onblocked = () => resolve();
            })
        )
      );
    }
  } catch {
    // ignore IndexedDB errors
  }

  // 5. Unregister service workers
  try {
    if ('serviceWorker' in navigator) {
      const registrations = await navigator.serviceWorker.getRegistrations();
      await Promise.all(registrations.map((reg) => reg.unregister()));
    }
  } catch {
    // ignore service worker errors
  }
};

const _origFetch = window.fetch.bind(window);

const ensureBackendAwake = async (): Promise<boolean> => {
  if (_wakePromise) return _wakePromise;
  _wakePromise = (async () => {
    _onWakeStatus?.('Backend is asleep — waking up server, please wait...');
    const maxAttempts = 15;
    for (let attempt = 1; attempt <= maxAttempts; attempt++) {
      const controller = new AbortController();
      const timeoutId = window.setTimeout(() => controller.abort(), 6000);
      try {
        const res = await _origFetch(`${API}/health`, { signal: controller.signal });
        window.clearTimeout(timeoutId);
        if (res.ok) {
          _onWakeStatus?.('Backend is awake.');
          return true;
        }
      } catch {
        window.clearTimeout(timeoutId);
      }
      if (attempt < maxAttempts) {
        await new Promise((resolve) => setTimeout(resolve, 2500));
      }
    }
    _onWakeStatus?.('Backend did not wake up in time — please try again in a moment.');
    return false;
  })().finally(() => {
    _wakePromise = null;
  });
  return _wakePromise;
};

window.fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
  const isApiCall = url.startsWith(API);
  const isHealthCheck = url === `${API}/health` || url.startsWith(`${API}/health?`);
  let nextInit = init;
  if (isApiCall) {
    const token = localStorage.getItem(TOKEN_KEY) || '';
    if (token) {
      const headers = new Headers(init?.headers || (input instanceof Request ? input.headers : undefined));
      if (!headers.has('Authorization')) {
        headers.set('Authorization', `Bearer ${token}`);
      }
      nextInit = { ...init, headers };
    }
  }

  let res: Response | null = null;
  let fetchErr: unknown = null;
  try {
    res = await _origFetch(input, nextInit);
  } catch (err) {
    fetchErr = err;
  }

  const isColdStartFailure =
    fetchErr !== null || (res !== null && (res.status === 502 || res.status === 503 || res.status === 504));

  if (isApiCall && !isHealthCheck && isColdStartFailure) {
    const awake = await ensureBackendAwake();
    if (awake) {
      res = await _origFetch(input, nextInit);
      fetchErr = null;
    }
  }

  if (fetchErr !== null) {
    throw fetchErr;
  }
  if (isApiCall && res!.status === 401 && _onUnauthorized) {
    _onUnauthorized();
  }
  return res!;
};

type Page =
  | 'dashboard'
  | 'discovery'
  | 'details'
  | 'apply_links'
  | 'approvals'
  | 'tracker'
  | 'automation'
  | 'profile';

type SortOrder = 'desc' | 'asc';
type HrFilter = 'all' | 'no_hr' | 'with_hr';
type SearchCategory = 'company' | 'role' | 'source';
type LinkedInIntakeMode = 'single' | 'upload' | 'gemini';
type BulkRow = { post_url: string; post_text: string };
type BulkResult = { url: string; status: string; score?: number | null; detail?: string };

interface JobRecord {
  job_id: string;
  company: string;
  job_title: string;
  job_description: string;
  job_location?: string;
  job_source: string;
  source_url: string;
  match_score?: number;
  eligibility_status: string;
  job_processing_status: string;
  ai_explanation?: string;
  created_date?: string;
  action_performed?: string;
  apply_status?: string;
  has_hr_contact?: boolean;
  hr_email?: string;
  recruiter_name?: string;
  verification_status?: string;
}

interface ApprovalRecord {
  job_id: string;
  recipient: string;
  email_subject: string;
  email_body: string;
  approval_status: string;
  gmail_message_id?: string;
  created_at?: string;
  company?: string;
  job_title?: string;
  cover_letter_text?: string;
  cover_letter_path?: string;
}

interface ApplicationRecord {
  job_id: string;
  company: string;
  job_title: string;
  job_source?: string;
  application_date?: string;
  email_status?: string;
  application_status?: string;
  interview_status?: string;
  follow_up_date?: string;
  recruiter_response?: string;
  notes?: string;
}

interface AutomationLog {
  execution_id: string;
  workflow_name: string;
  start_time?: string;
  end_time?: string;
  execution_status: string;
  error_details?: string;
}

interface RecentActivityItem {
  type?: string;
  title: string;
  detail?: string;
  timestamp?: string;
  tab?: string;
  job_id?: string;
}

interface DailyReport {
  jobs_discovered?: number;
  jobs_eligible?: number;
  jobs_rejected?: number;
  jobs_above_7?: number;
  verified_hr_contacts?: number;
  hr_contacts_found?: number;
  unverified_hr_emails?: number;
  hr_contacts_not_found?: number;
  contact_discovery_success_rate?: number;
  pending_approvals?: number;
  emails_approved_and_sent?: number;
  failed_operations?: number;
  automation_runs?: number;
  jobs_applied?: number;
  source_breakdown?: Record<string, number>;
  recent_activity?: RecentActivityItem[];
}

interface ProfileFormState {
  full_name: string;
  email: string;
  phone: string;
  total_experience_years: string;
  notice_period: string;
  linkedin_url: string;
  portfolio_url: string;
  github_url: string;
  target_roles: string;
  excluded_roles: string;
  preferred_locations: string;
  salary_min_lpa: string;
  salary_max_lpa: string;
  skills: string;
  summary: string;
}

const formatFetchedTime = (iso?: string) => {
  if (!iso) return '-';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString('en-IN', {
    day: '2-digit',
    month: 'short',
    year: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
    hour12: true,
  });
};

const inDateRange = (iso: string | undefined, fromVal: string, toVal: string): boolean => {
  if (!fromVal && !toVal) return true;
  if (!iso) return false;
  const ts = new Date(iso).getTime();
  if (Number.isNaN(ts)) return false;
  if (fromVal) {
    const fromTs = new Date(`${fromVal}T00:00:00`).getTime();
    if (!Number.isNaN(fromTs) && ts < fromTs) return false;
  }
  if (toVal) {
    const toTs = new Date(`${toVal}T23:59:59.999`).getTime();
    if (!Number.isNaN(toTs) && ts > toTs) return false;
  }
  return true;
};

const parseGeminiBulkInput = (raw: string): BulkRow[] => {
  const trimmed = raw.trim();
  if (!trimmed) return [];
  const cleaned = trimmed.replace(/^```(?:json|csv|tsv)?\s*/i, '').replace(/\s*```$/i, '').trim();
  const extractRow = (item: any): BulkRow => {
    const rawUrl = String(
      item?.post_url || item?.url || item?.link || item?.linkedin_url || item?.linkedinUrl || item?.postUrl || ''
    ).trim();
    const rawText = String(
      item?.post_text ||
        item?.description ||
        item?.post_description ||
        item?.job_description ||
        item?.text ||
        item?.content ||
        item?.body ||
        item?.post ||
        item?.desc ||
        ''
    ).trim();
    let postUrl = rawUrl;
    if (!postUrl && rawText) {
      const m = rawText.match(/https?:\/\/(?:[a-z0-9-]+\.)?(?:linkedin\.com|lnkd\.in)\/[^\s,;"'<>)]+/i);
      if (m) postUrl = m[0].replace(/[.,;:]+$/, '');
    }
    return { post_url: postUrl, post_text: rawText };
  };
  // Try JSON array or single JSON object first
  if (cleaned.startsWith('[') || cleaned.startsWith('{')) {
    try {
      const parsed = JSON.parse(cleaned);
      const list = Array.isArray(parsed) ? parsed : [parsed];
      return list.map(extractRow).filter((r) => r.post_url || r.post_text);
    } catch {
      // fall through to CSV/TSV
    }
  }
  // Fallback: TSV or CSV lines
  const lines = cleaned.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  if (lines.length === 0) return [];
  const rows: BulkRow[] = [];
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (i === 0 && /^(url|link|linkedin)/i.test(line) && /(desc|text|body)/i.test(line)) continue;
    let url = '';
    let desc = '';
    if (line.includes('\t')) {
      const parts = line.split('\t');
      url = (parts[0] || '').trim();
      desc = parts.slice(1).join(' ').trim();
    } else {
      const commaIdx = line.indexOf(',');
      if (commaIdx > -1) {
        url = line.slice(0, commaIdx).replace(/^"|"$/g, '').trim();
        desc = line.slice(commaIdx + 1).replace(/^"|"$/g, '').trim();
      } else if (line.startsWith('http')) {
        url = line;
      } else {
        desc = line;
      }
    }
    if (url || desc) rows.push({ post_url: url, post_text: desc });
  }
  return rows;
};

const sortByDate = <T,>(items: T[], getDate: (item: T) => string | undefined, order: SortOrder): T[] => {
  return [...items].sort((a, b) => {
    const ta = getDate(a) ? new Date(getDate(a) as string).getTime() : 0;
    const tb = getDate(b) ? new Date(getDate(b) as string).getTime() : 0;
    const safeA = Number.isNaN(ta) ? 0 : ta;
    const safeB = Number.isNaN(tb) ? 0 : tb;
    return order === 'desc' ? safeB - safeA : safeA - safeB;
  });
};

const normalizeApprovalStatus = (status?: string): string => {
  const s = (status || '').trim();
  const lower = s.toLowerCase();
  if (!s || lower === 'pending' || lower === 'pending approval' || lower === 'waiting' || lower === 'waiting for approval' || lower === 'draft') {
    return 'Waiting for approval';
  }
  if (lower === 'approved') return 'Approved';
  if (lower === 'rejected') return 'Rejected';
  if (lower === 'send_failed_locked') return 'Send Failed (Locked)';
  if (lower === 'sent' || lower === 'mail sent') return 'Sent';
  return s;
};

const badgeToneClass = (value?: string): string => {
  const lower = (value || '').toLowerCase();
  if (
    lower.includes('sent') ||
    lower.includes('approved') ||
    lower.includes('applied') ||
    lower.includes('eligible') ||
    lower.includes('success') ||
    lower.includes('completed') ||
    lower === 'ok'
  ) {
    return 'success';
  }
  if (lower.includes('reject') || lower.includes('fail') || lower.includes('error') || lower.includes('ineligible')) {
    return 'danger';
  }
  if (lower.includes('waiting') || lower.includes('pending') || lower.includes('clicked') || lower.includes('review')) {
    return 'warning';
  }
  if (lower.includes('new') || lower.includes('not applied') || lower.includes('no hr')) {
    return 'neutral';
  }
  return '';
};

const normalizeTab = (tab?: string): Page => {
  const t = (tab || '').toLowerCase().trim();
  if (t === 'discovery' || t === 'jobs') return 'discovery';
  if (t === 'details' || t === 'job_details') return 'details';
  if (t === 'apply_links' || t === 'apply-links' || t === 'apply_link' || t === 'apply-link-area') return 'apply_links';
  if (t === 'approvals' || t === 'approval') return 'approvals';
  if (t === 'tracker' || t === 'applications') return 'tracker';
  if (t === 'automation' || t === 'logs') return 'automation';
  if (t === 'profile' || t === 'settings') return 'profile';
  return 'dashboard';
};

export default function App() {
  const [authRequired, setAuthRequired] = useState(false);
  const [adminInput, setAdminInput] = useState('');
  const [authError, setAuthError] = useState('');
  const [logoutMsg, setLogoutMsg] = useState('');
  const [loggingOut, setLoggingOut] = useState(false);
  const [page, setPage] = useState<Page>('dashboard');
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);

  const [report, setReport] = useState<DailyReport>({});
  const [jobs, setJobs] = useState<JobRecord[]>([]);
  const [applyLinks, setApplyLinks] = useState<JobRecord[]>([]);
  const [applyHrFilter, setApplyHrFilter] = useState<HrFilter>('all');
  const [approvals, setApprovals] = useState<ApprovalRecord[]>([]);
  const [applications, setApplications] = useState<ApplicationRecord[]>([]);
  const [logs, setLogs] = useState<AutomationLog[]>([]);
  const [profile, setProfile] = useState<any>(null);

  const [selectedJob, setSelectedJob] = useState<JobRecord | null>(null);
  const [savedScrollY, setSavedScrollY] = useState(0);

  const [liUrl, setLiUrl] = useState('');
  const [liText, setLiText] = useState('');
  const [liMode, setLiMode] = useState<LinkedInIntakeMode>('single');
  const [liBulkText, setLiBulkText] = useState('');
  const [liBulkRows, setLiBulkRows] = useState<BulkRow[]>([]);
  const [liBulkRunning, setLiBulkRunning] = useState(false);
  const [liBulkProgress, setLiBulkProgress] = useState({ done: 0, total: 0, accepted: 0, review: 0, rejected: 0, failed: 0 });
  const [liBulkResults, setLiBulkResults] = useState<BulkResult[]>([]);
  const bulkFileRef = useRef<HTMLInputElement | null>(null);

  const [appLoading, setAppLoading] = useState(true);
  const [usingCache, setUsingCache] = useState(false);
  const [busyJobs, setBusyJobs] = useState<Record<string, boolean>>({});
  const [statusMsg, setStatusMsg] = useState('');
  const [auto1Enabled, setAuto1Enabled] = useState(true);
  const [auto2Enabled, setAuto2Enabled] = useState(true);

  // Filters & sorting
  const [discFrom, setDiscFrom] = useState('');
  const [discTo, setDiscTo] = useState('');
  const [discSearchCat, setDiscSearchCat] = useState<SearchCategory>('company');
  const [discSearch, setDiscSearch] = useState('');
  const [discEligibility, setDiscEligibility] = useState('all');
  const [discScoreFilter, setDiscScoreFilter] = useState('all');

  const [appFrom, setAppFrom] = useState('');
  const [appTo, setAppTo] = useState('');
  const [appSort, setAppSort] = useState<SortOrder>('desc');
  const [appSearchCat, setAppSearchCat] = useState<SearchCategory>('company');
  const [appSearch, setAppSearch] = useState('');

  const [trackFrom, setTrackFrom] = useState('');
  const [trackTo, setTrackTo] = useState('');
  const [trackSort, setTrackSort] = useState<SortOrder>('desc');
  const [trackSearchCat, setTrackSearchCat] = useState<SearchCategory>('company');
  const [trackSearch, setTrackSearch] = useState('');

  const [autoFrom, setAutoFrom] = useState('');
  const [autoTo, setAutoTo] = useState('');
  const [autoSort, setAutoSort] = useState<SortOrder>('desc');
  const [automationRunning, setAutomationRunning] = useState(false);
  const [quizTopic, setQuizTopic] = useState('');
  const [quizSending, setQuizSending] = useState(false);
  const [customQuizTopics, setCustomQuizTopics] = useState<{ id: number; topic: string; created_at?: string }[]>([]);
  const [autoQuizTopics, setAutoQuizTopics] = useState<{ id: number; topic: string; created_at?: string }[]>([]);
  const [newCustomQuizTopic, setNewCustomQuizTopic] = useState('');
  const [newAutoQuizTopic, setNewAutoQuizTopic] = useState('');
  const [editingQuizTopic, setEditingQuizTopic] = useState<{ listType: 'custom' | 'automatic'; id: number; topic: string } | null>(null);

  // Profile dual edit state
  const [editingProfileField, setEditingProfileField] = useState<keyof ProfileFormState | null>(null);
  const [inlineProfileVal, setInlineProfileVal] = useState('');
  const [showFullProfileForm, setShowFullProfileForm] = useState(false);

  // HR Contact Intelligence, ATS Watchlist & Snov.io quota
  const [hrContacts, setHrContacts] = useState<any[]>([]);
  const [watchlist, setWatchlist] = useState<any[]>([]);
  const [snovUsage, setSnovUsage] = useState<any>(null);
  const [hrDomainInput, setHrDomainInput] = useState('');
  const [editingHrId, setEditingHrId] = useState<string | null>(null);
  const [hrEditForm, setHrEditForm] = useState({
    recruiter_name: '',
    hr_designation: '',
    hr_email: '',
    linkedin_profile: '',
    company_domain: '',
    verification_status: 'Verified',
  });
  const [newWatchCompany, setNewWatchCompany] = useState('');
  const [newWatchAts, setNewWatchAts] = useState('greenhouse');
  const [newWatchSlug, setNewWatchSlug] = useState('');
  const [newWatchDomain, setNewWatchDomain] = useState('');

  // Inline email edit state (shared between Job Details & Approval Center)
  const [editingJobId, setEditingJobId] = useState<string | null>(null);
  const [editRecipient, setEditRecipient] = useState('');
  const [editSubject, setEditSubject] = useState('');
  const [editBody, setEditBody] = useState('');

  // Profile form & resume upload
  const [profileForm, setProfileForm] = useState<ProfileFormState>(EMPTY_PROFILE_FORM);
  const [resumeFile, setResumeFile] = useState<File | null>(null);
  const [uploadingResume, setUploadingResume] = useState(false);
  const [savingProfile, setSavingProfile] = useState(false);
  const resumeInputRef = useRef<HTMLInputElement | null>(null);

  const syncProfileForm = (p: any) => {
    if (!p) return;
    setProfileForm({
      full_name: p.full_name ?? '',
      email: p.email ?? '',
      phone: p.phone ?? '',
      total_experience_years: String(p.total_experience_years ?? ''),
      notice_period: p.notice_period ?? '',
      linkedin_url: p.linkedin_url ?? '',
      portfolio_url: p.portfolio_url ?? '',
      github_url: p.github_url ?? '',
      target_roles: Array.isArray(p.target_roles) ? p.target_roles.join(', ') : '',
      excluded_roles: Array.isArray(p.excluded_roles) ? p.excluded_roles.join(', ') : '',
      preferred_locations: Array.isArray(p.preferred_locations) ? p.preferred_locations.join(', ') : '',
      salary_min_lpa: String(p.salary_min_lpa ?? ''),
      salary_max_lpa: String(p.salary_max_lpa ?? ''),
      skills: Array.isArray(p.skills) ? p.skills.join(', ') : '',
      summary: p.summary ?? '',
    });
  };

  const fetchApplyLinks = useCallback(async (filter: HrFilter) => {
    const res = await fetch(`${API}/api/apply-links?hr_filter=${filter}`);
    if (res.ok) {
      const data = await res.json();
      setApplyLinks(Array.isArray(data) ? data : []);
    }
  }, []);

  const safeFetchJson = async (url: string): Promise<any> => {
    const res = await fetch(url);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return res.json();
  };

  const refreshAll = useCallback(async () => {
    const results = await Promise.allSettled([
      safeFetchJson(`${API}/api/reports/daily`),
      safeFetchJson(`${API}/api/jobs`),
      safeFetchJson(`${API}/api/apply-links?hr_filter=${applyHrFilter}`),
      safeFetchJson(`${API}/api/approvals`),
      safeFetchJson(`${API}/api/applications`),
      safeFetchJson(`${API}/api/discovery/logs`),
      safeFetchJson(`${API}/api/profile`),
      safeFetchJson(`${API}/api/hr/contacts`),
      safeFetchJson(`${API}/api/watchlist`),
      safeFetchJson(`${API}/api/snov/usage`),
      safeFetchJson(`${API}/api/quiz/topics/custom`),
      safeFetchJson(`${API}/api/quiz/topics/automatic`),
    ]);

    const val = <T,>(idx: number): T | undefined =>
      results[idx].status === 'fulfilled' ? (results[idx] as PromiseFulfilledResult<T>).value : undefined;

    const r = val<DailyReport>(0);
    const j = val<JobRecord[]>(1);
    const al = val<JobRecord[]>(2);
    const a = val<ApprovalRecord[]>(3);
    const apps = val<ApplicationRecord[]>(4);
    const l = val<AutomationLog[]>(5);
    const p = val<any>(6);
    const hrs = val<any[]>(7);
    const wl = val<any[]>(8);
    const snov = val<any>(9);
    const cqt = val<{ id: number; topic: string; created_at?: string }[]>(10);
    const aqt = val<{ id: number; topic: string; created_at?: string }[]>(11);
    if (cqt) setCustomQuizTopics(cqt);
    if (aqt) setAutoQuizTopics(aqt);

    const anySucceeded = results.some((item) => item.status === 'fulfilled');
    if (anySucceeded) {
      setUsingCache(false);
      setAppLoading(false);
    }

    if (r) setReport(r);
    if (Array.isArray(j)) {
      setJobs(j);
      setSelectedJob((prev) => (prev ? j.find((item) => item.job_id === prev.job_id) || prev : null));
    }
    if (Array.isArray(al)) setApplyLinks(al);
    if (Array.isArray(a)) setApprovals(a);
    if (Array.isArray(apps)) setApplications(apps);
    if (Array.isArray(l)) setLogs(l);
    if (p) {
      setProfile(p);
      syncProfileForm(p);
    }
    if (Array.isArray(hrs)) setHrContacts(hrs);
    if (Array.isArray(wl)) setWatchlist(wl);
    if (snov) setSnovUsage(snov);

    if (anySucceeded) {
      try {
        localStorage.setItem(
          CACHE_KEY,
          JSON.stringify({
            report: r ?? report,
            jobs: Array.isArray(j) ? j : jobs,
            applyLinks: Array.isArray(al) ? al : applyLinks,
            approvals: Array.isArray(a) ? a : approvals,
            applications: Array.isArray(apps) ? apps : applications,
            logs: Array.isArray(l) ? l : logs,
            profile: p ?? profile,
            hrContacts: Array.isArray(hrs) ? hrs : hrContacts,
            watchlist: Array.isArray(wl) ? wl : watchlist,
            snovUsage: snov ?? snovUsage,
            customQuizTopics: Array.isArray(cqt) ? cqt : customQuizTopics,
            autoQuizTopics: Array.isArray(aqt) ? aqt : autoQuizTopics,
          })
        );
      } catch {
        // ignore storage quota errors
      }
    }
    return anySucceeded;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [applyHrFilter]);

  useEffect(() => {
    let cancelled = false;
    // 1. Hydrate immediately from localStorage cache so page never renders blank
    try {
      const cachedRaw = localStorage.getItem(CACHE_KEY);
      if (cachedRaw) {
        const cached = JSON.parse(cachedRaw);
        if (cached.report) setReport(cached.report);
        if (Array.isArray(cached.jobs)) setJobs(cached.jobs);
        if (Array.isArray(cached.applyLinks)) setApplyLinks(cached.applyLinks);
        if (Array.isArray(cached.approvals)) setApprovals(cached.approvals);
        if (Array.isArray(cached.applications)) setApplications(cached.applications);
        if (Array.isArray(cached.logs)) setLogs(cached.logs);
        if (cached.profile) {
          setProfile(cached.profile);
          syncProfileForm(cached.profile);
        }
        if (Array.isArray(cached.hrContacts)) setHrContacts(cached.hrContacts);
        if (Array.isArray(cached.watchlist)) setWatchlist(cached.watchlist);
        if (cached.snovUsage) setSnovUsage(cached.snovUsage);
        if (Array.isArray(cached.customQuizTopics)) setCustomQuizTopics(cached.customQuizTopics);
        if (Array.isArray(cached.autoQuizTopics)) setAutoQuizTopics(cached.autoQuizTopics);
        setUsingCache(true);
      }
    } catch {
      // ignore corrupted cache
    }

    // 2. Wake backend immediately on load with bounded 6s per-attempt timeout
    const wakeAndLoad = async () => {
      const maxAttempts = 15;
      for (let attempt = 1; attempt <= maxAttempts && !cancelled; attempt++) {
        const controller = new AbortController();
        const timeoutId = window.setTimeout(() => controller.abort(), 6000);
        try {
          const res = await fetch(`${API}/health`, { signal: controller.signal });
          window.clearTimeout(timeoutId);
          if (res.ok) {
            if (!cancelled) {
              await refreshAll();
              setAppLoading(false);
            }
            return;
          }
        } catch {
          window.clearTimeout(timeoutId);
          // backend still starting up
        }
        if (!cancelled) {
          await new Promise((resolve) => setTimeout(resolve, 2500));
        }
      }
      if (!cancelled) {
        setAppLoading(false);
        setStatusMsg('Backend did not respond in time — click Refresh Metrics in a moment.');
      }
    };

    wakeAndLoad();

    // Keep backend awake every 13 minutes while this browser tab is open & visible
    const keepAliveTimer = window.setInterval(() => {
      if (document.visibilityState === 'visible') {
        fetch(`${API}/health`).catch(() => {});
      }
    }, 13 * 60 * 1000);

    return () => {
      cancelled = true;
      window.clearInterval(keepAliveTimer);
    };
  }, [refreshAll]);

  useEffect(() => {
    if (authRequired) return;
    const checkStatus = async () => {
      try {
        const res = await fetch(`${API}/api/discovery/status`);
        if (res.ok) {
          const data = await res.json();
          setAutomationRunning(Boolean(data.is_running));
        }
      } catch {
        // ignore transient poll errors
      }
    };
    checkStatus();
    const timer = window.setInterval(checkStatus, 4000);
    return () => window.clearInterval(timer);
  }, [authRequired]);

  useEffect(() => {
    if (authRequired) return;
    fetchApplyLinks(applyHrFilter).catch(() => {});
  }, [applyHrFilter, fetchApplyLinks, authRequired]);

  const navigateTo = (target: Page) => {
    setPage(target);
    setMobileMenuOpen(false);
  };

  const viewJobDetails = async (job: JobRecord) => {
    setSavedScrollY(window.scrollY);
    setSelectedJob(job);
    setEditingJobId(null);
    navigateTo('details');
    window.scrollTo({ top: 0, behavior: 'auto' });

    try {
      const res = await fetch(`${API}/api/jobs/${job.job_id}/viewed`, { method: 'POST' });
      if (res.ok) {
        const data = await res.json();
        const updatedAction = data.action_performed || 'Viewed';
        setJobs((prev) =>
          prev.map((item) => (item.job_id === job.job_id ? { ...item, action_performed: updatedAction } : item))
        );
        setSelectedJob((prev) => (prev && prev.job_id === job.job_id ? { ...prev, action_performed: updatedAction } : prev));
      }
    } catch {
      // Keep UI responsive even if viewed tracking call fails
    }
  };

  const backToDiscovery = () => {
    navigateTo('discovery');
    requestAnimationFrame(() => {
      window.scrollTo({ top: savedScrollY, behavior: 'auto' });
      setTimeout(() => window.scrollTo({ top: savedScrollY, behavior: 'auto' }), 40);
    });
  };

  const submitLinkedIn = async () => {
    const cleanUrl = liUrl.trim();
    const cleanText = liText.trim();
    if (!cleanUrl && cleanText.length < 5) {
      setStatusMsg('Please enter a LinkedIn post URL or paste at least 5 characters of post description.');
      return;
    }
    try {
      const res = await fetch(`${API}/api/linkedin/intake`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ post_url: cleanUrl, post_text: cleanText }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setStatusMsg(`LinkedIn intake failed: ${data.detail || `HTTP ${res.status}`}`);
        return;
      }
      setStatusMsg(`LinkedIn intake: ${data.eligibility?.decision ?? data.detail}`);
      setLiUrl('');
      setLiText('');
      refreshAll();
    } catch (err: any) {
      const msg = err?.message || 'Network error';
      setStatusMsg(
        msg.toLowerCase().includes('failed to fetch')
          ? `Backend unreachable at ${API} — ensure the API server is running or awake and try again.`
          : `LinkedIn intake failed: ${msg}`
      );
    }
  };

  const downloadSampleCsv = () => {
    const csvContent =
      'linkedin_url,post_description\n' +
      '"https://www.linkedin.com/posts/example-1","Hiring .NET Backend Developer (2+ yrs), C#, ASP.NET Core, Azure, SQL Server. Immediate joiner preferred. HR: hr@example.com"\n' +
      '"https://www.linkedin.com/posts/example-2","Looking for Senior ASP.NET Core & Angular Engineer in Chennai / Hybrid. Send resume to careers@example.com"\n';
    const blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'linkedin_bulk_template.csv';
    a.click();
    URL.revokeObjectURL(url);
  };

  const handleBulkFileUpload = async (file: File | null) => {
    if (!file) return;
    setStatusMsg(`Parsing ${file.name}...`);
    const fd = new FormData();
    fd.append('file', file);
    try {
      const res = await fetch(`${API}/api/linkedin/parse-upload`, { method: 'POST', body: fd });
      const data = await res.json();
      if (!res.ok) {
        setStatusMsg(`File parse failed: ${data.detail || 'Invalid file'}`);
        return;
      }
      const rows: BulkRow[] = Array.isArray(data.rows) ? data.rows : [];
      setLiBulkRows(rows);
      setLiBulkResults([]);
      setLiBulkProgress({ done: 0, total: rows.length, accepted: 0, review: 0, rejected: 0, failed: 0 });
      setStatusMsg(`Loaded ${rows.length} row(s) from ${file.name}. Click "Analyze & Import All" to start.`);
    } catch {
      setStatusMsg('Could not parse file. Ensure the backend is awake and try again.');
    }
  };

  const runBulkLinkedInIntake = async (rowsToProcess: BulkRow[]) => {
    if (!rowsToProcess.length) {
      setStatusMsg('No rows found to process.');
      return;
    }
    setLiBulkRunning(true);
    setLiBulkResults([]);
    let accepted = 0;
    let review = 0;
    let rejected = 0;
    let failed = 0;
    setLiBulkProgress({ done: 0, total: rowsToProcess.length, accepted: 0, review: 0, rejected: 0, failed: 0 });

    const postRowWithRetry = async (row: BulkRow): Promise<Response> => {
      const maxAttempts = 3;
      let lastErr: unknown;
      for (let attempt = 1; attempt <= maxAttempts; attempt++) {
        const controller = new AbortController();
        const timeoutId = window.setTimeout(() => controller.abort(), 45000);
        try {
          const res = await fetch(`${API}/api/linkedin/intake`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ post_url: row.post_url || '', post_text: row.post_text || '' }),
            signal: controller.signal,
          });
          window.clearTimeout(timeoutId);
          return res;
        } catch (err) {
          window.clearTimeout(timeoutId);
          lastErr = err;
          if (attempt < maxAttempts) {
            await new Promise((r) => setTimeout(r, attempt * 1500));
          }
        }
      }
      throw lastErr;
    };

    const out: BulkResult[] = [];
    for (let i = 0; i < rowsToProcess.length; i++) {
      const row = rowsToProcess[i];
      const snippet = (row.post_text || '').replace(/\s+/g, ' ').slice(0, 48);
      const rowLabel = row.post_url || (snippet ? `Row ${i + 1}: ${snippet}…` : `Row ${i + 1}`);
      try {
        const res = await postRowWithRetry(row);
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          failed++;
          out.push({ url: rowLabel, status: 'FAILED', detail: data.detail || `HTTP ${res.status}` });
        } else {
          const decision = String(data.eligibility?.decision || 'REVIEW').toUpperCase();
          if (decision === 'ACCEPT') accepted++;
          else if (decision === 'REJECT') rejected++;
          else review++;
          out.push({
            url: rowLabel,
            status: decision,
            score: data.scoring?.match_score ?? null,
            detail: data.storage_action || '',
          });
        }
      } catch (err: any) {
        failed++;
        const rawMsg = err?.name === 'AbortError' ? 'Request timed out' : (err?.message || 'Network error');
        const friendly = rawMsg.toLowerCase().includes('failed to fetch')
          ? `Backend unreachable (${API}) — check server/connection`
          : rawMsg;
        out.push({ url: rowLabel, status: 'FAILED', detail: friendly });
      }
      setLiBulkResults([...out]);
      setLiBulkProgress({ done: i + 1, total: rowsToProcess.length, accepted, review, rejected, failed });
    }
    setLiBulkRunning(false);
    setStatusMsg(`Bulk intake done: ${accepted} accepted, ${review} review, ${rejected} rejected, ${failed} failed.`);
    refreshAll();
  };

  const runDiscovery = async (useMock = false) => {
    setAutomationRunning(true);
    try {
      const res = await fetch(`${API}/api/discovery/run?use_mock_feeds=${useMock}`, { method: 'POST' });
      const data = await res.json();
      setStatusMsg(
        `Discovery run ${data.run_id} (${useMock ? 'mock' : 'live'}): ${data.jobs_fetched} fetched, ${
          data.inaccessible_sources?.length ?? 0
        } inaccessible reported.`
      );
      refreshAll();
    } finally {
      setAutomationRunning(false);
    }
  };

  const updateApplyStatus = async (jobId: string, status: 'Apply button clicked' | 'Applied' | 'Rejected', sourceUrl?: string) => {
    if (status === 'Apply button clicked' && sourceUrl) {
      window.open(sourceUrl, '_blank', 'noopener,noreferrer');
    }
    const res = await fetch(`${API}/api/jobs/${jobId}/apply-status`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ status }),
    });
    const data = await res.json();
    if (!res.ok) {
      setStatusMsg(`Status update failed: ${data.detail || 'Error'}`);
      return;
    }
    setStatusMsg(`Updated ${jobId}: ${data.apply_status || status}`);
    refreshAll();
  };

  const setJobBusy = (jobId: string, busy: boolean) => {
    setBusyJobs((prev) => ({ ...prev, [jobId]: busy }));
  };

  const handleApprovalAction = async (jobId: string, action: 'approve' | 'reject' | 'send') => {
    if (busyJobs[jobId]) return;
    setJobBusy(jobId, true);
    try {
      const res = await fetch(`${API}/api/approvals/${jobId}/${action}`, { method: 'POST' });
      const data = await res.json();
      setStatusMsg(`Approval action (${action}): ${data.status} ${data.reason || ''}`);
      refreshAll();
    } finally {
      setJobBusy(jobId, false);
    }
  };

  const handleApproveAndSend = async (approval: ApprovalRecord) => {
    if (busyJobs[approval.job_id]) return;
    setJobBusy(approval.job_id, true);
    try {
      const norm = normalizeApprovalStatus(approval.approval_status);
      if (norm !== 'Approved' && norm !== 'Sent') {
        const appRes = await fetch(`${API}/api/approvals/${approval.job_id}/approve`, { method: 'POST' });
        const appData = await appRes.json();
        if (!appRes.ok) {
          setStatusMsg(`Approve failed: ${appData.detail || appData.reason || 'Error'}`);
          return;
        }
      }
      const sendRes = await fetch(`${API}/api/approvals/${approval.job_id}/send`, { method: 'POST' });
      const sendData = await sendRes.json();
      setStatusMsg(`Approve & Send: ${sendData.status} ${sendData.reason || ''}`);
      refreshAll();
    } finally {
      setJobBusy(approval.job_id, false);
    }
  };

  const checkGmailStatus = async () => {
    try {
      const res = await fetch(`${API}/api/gmail/status`);
      const data = await res.json();
      setStatusMsg(`Gmail OAuth (${data.status || 'unknown'}): ${data.message || 'Checked.'}`);
    } catch {
      setStatusMsg('Failed to check Gmail OAuth status.');
    }
  };

  const startEditApproval = (a: ApprovalRecord) => {
    setEditingJobId(a.job_id);
    setEditRecipient(a.recipient);
    setEditSubject(a.email_subject);
    setEditBody(a.email_body);
  };

  const saveEditApproval = async (jobId: string) => {
    const res = await fetch(`${API}/api/approvals/${jobId}/edit`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        recipient: editRecipient,
        subject: editSubject,
        body: editBody,
      }),
    });
    const data = await res.json();
    if (!res.ok) {
      setStatusMsg(`Save email edit failed: ${data.detail || 'Error'}`);
      return;
    }
    setStatusMsg(`Updated email draft for ${jobId}.`);
    setEditingJobId(null);
    await refreshAll();
  };

  const sendToTelegramApproval = async (jobId: string) => {
    if (busyJobs[jobId]) return;
    setJobBusy(jobId, true);
    try {
      const res = await fetch(`${API}/api/approvals/${jobId}/draft`, { method: 'POST' });
      const data = await res.json();
      if (!res.ok) {
        setStatusMsg(`Cannot queue approval: ${data.detail}`);
        return;
      }
      if (data.status === 'already_drafted') {
        setStatusMsg(`Approval draft already exists for ${jobId} (duplicate Telegram message prevented).`);
      } else {
        setStatusMsg(`Approval draft created for ${jobId} (Telegram delivered: ${data.telegram_card?.delivered ? 'YES' : 'MOCK'})`);
      }
      refreshAll();
    } finally {
      setJobBusy(jobId, false);
    }
  };

  const syncTelegramClicks = async () => {
    const res = await fetch(`${API}/api/telegram/poll`, { method: 'POST' });
    const data = await res.json();
    setStatusMsg(`Synced ${data.processed} Telegram button click(s).`);
    refreshAll();
  };

  const sendQuizNow = async (overrideTopic?: string) => {
    if (quizSending) return;
    setQuizSending(true);
    try {
      const topicVal = (overrideTopic !== undefined ? overrideTopic : quizTopic).trim();
      const res = await fetch(`${API}/api/quiz/send`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ topic: topicVal || null, list_type: 'custom' }),
      });
      const data = await res.json();
      if (!res.ok) {
        setStatusMsg(`Quiz trigger failed: ${data.detail || res.statusText}`);
        return;
      }
      const topicLabel = topicVal ? ` (${topicVal})` : ' (Custom List / Random)';
      setStatusMsg(`Sent ${data.sent_count ?? 0} quiz MCQ(s)${topicLabel} to @jobpilot_quiz_bot via ${data.mode || 'ai'}.`);
    } catch (err: any) {
      setStatusMsg(`Quiz trigger error: ${err?.message || String(err)}`);
    } finally {
      setQuizSending(false);
    }
  };

  const addQuizTopic = async (listType: 'custom' | 'automatic') => {
    const raw = listType === 'custom' ? newCustomQuizTopic : newAutoQuizTopic;
    const topic = raw.trim();
    if (!topic) return;
    const res = await fetch(`${API}/api/quiz/topics/${listType}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ topic }),
    });
    const data = await res.json();
    if (!res.ok) {
      setStatusMsg(`Could not add topic: ${data.detail || res.statusText}`);
      return;
    }
    if (listType === 'custom') setNewCustomQuizTopic('');
    else setNewAutoQuizTopic('');
    setStatusMsg(`Added "${topic}" to ${listType === 'custom' ? 'Custom' : 'Automatic'} Quiz List.`);
    refreshAll();
  };

  const saveEditedQuizTopic = async () => {
    if (!editingQuizTopic) return;
    const topic = editingQuizTopic.topic.trim();
    if (!topic) return;
    const res = await fetch(`${API}/api/quiz/topics/${editingQuizTopic.listType}/${editingQuizTopic.id}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ topic }),
    });
    const data = await res.json();
    if (!res.ok) {
      setStatusMsg(`Could not update topic: ${data.detail || res.statusText}`);
      return;
    }
    setEditingQuizTopic(null);
    setStatusMsg(`Updated quiz topic to "${topic}".`);
    refreshAll();
  };

  const removeQuizTopic = async (listType: 'custom' | 'automatic', itemId: number) => {
    const res = await fetch(`${API}/api/quiz/topics/${listType}/${itemId}`, { method: 'DELETE' });
    if (!res.ok) {
      setStatusMsg('Could not delete quiz topic.');
      return;
    }
    if (editingQuizTopic?.listType === listType && editingQuizTopic?.id === itemId) {
      setEditingQuizTopic(null);
    }
    setStatusMsg(`Removed topic from ${listType === 'custom' ? 'Custom' : 'Automatic'} Quiz List.`);
    refreshAll();
  };

  const findHRForJob = async (jobId: string) => {
    const res = await fetch(`${API}/api/hr/find/${jobId}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ company_domain: hrDomainInput.trim(), use_snov: true }),
    });
    const data = await res.json();
    setStatusMsg(`HR Discovery: ${data.verification_status} (${data.hr_email || 'No email found'}) via ${data.contact_source}`);
    refreshAll();
  };

  const verifyHR = async (contactId: string) => {
    const res = await fetch(`${API}/api/hr/verify/${contactId}`, { method: 'POST' });
    const data = await res.json();
    if (!res.ok) {
      setStatusMsg(`Verify failed: ${data.detail}`);
      return;
    }
    setStatusMsg(`Email verified: ${data.verification_status}`);
    refreshAll();
  };

  const saveHREdit = async (contactId: string) => {
    const res = await fetch(`${API}/api/hr/${contactId}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(hrEditForm),
    });
    if (res.ok) {
      setEditingHrId(null);
      setStatusMsg('HR contact updated.');
      refreshAll();
    }
  };

  const addWatchlist = async () => {
    if (!newWatchCompany.trim() || !newWatchSlug.trim()) return;
    await fetch(`${API}/api/watchlist`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        company_name: newWatchCompany.trim(),
        ats_type: newWatchAts,
        board_slug: newWatchSlug.trim(),
        company_domain: newWatchDomain.trim(),
      }),
    });
    setNewWatchCompany('');
    setNewWatchSlug('');
    setNewWatchDomain('');
    setStatusMsg('Added company to ATS Watchlist.');
    refreshAll();
  };

  const removeWatchlist = async (id: number) => {
    await fetch(`${API}/api/watchlist/${id}`, { method: 'DELETE' });
    refreshAll();
  };

  const saveProfile = async (e: React.FormEvent) => {
    e.preventDefault();
    setSavingProfile(true);
    try {
      const splitList = (val: string) =>
        val
          .split(',')
          .map((s) => s.trim())
          .filter(Boolean);
      const payload = {
        ...(profile || {}),
        full_name: profileForm.full_name.trim(),
        email: profileForm.email.trim(),
        phone: profileForm.phone.trim(),
        total_experience_years: Number(profileForm.total_experience_years) || 0,
        notice_period: profileForm.notice_period.trim(),
        linkedin_url: profileForm.linkedin_url.trim(),
        portfolio_url: profileForm.portfolio_url.trim(),
        github_url: profileForm.github_url.trim(),
        target_roles: splitList(profileForm.target_roles),
        excluded_roles: splitList(profileForm.excluded_roles),
        preferred_locations: splitList(profileForm.preferred_locations),
        salary_min_lpa: Number(profileForm.salary_min_lpa) || 0,
        salary_max_lpa: Number(profileForm.salary_max_lpa) || 0,
        skills: splitList(profileForm.skills),
        summary: profileForm.summary.trim(),
      };
      const res = await fetch(`${API}/api/profile`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) {
        setStatusMsg(`Profile update failed: ${data.detail || 'Validation error'}`);
      } else {
        setStatusMsg('Profile updated and live-reloaded successfully.');
        setProfile(data);
        syncProfileForm(data);
      }
    } finally {
      setSavingProfile(false);
    }
  };

  const uploadResumePdf = async () => {
    if (!resumeFile) {
      setStatusMsg('Select a .pdf resume file first.');
      return;
    }
    setUploadingResume(true);
    try {
      const fd = new FormData();
      fd.append('file', resumeFile);
      const res = await fetch(`${API}/api/profile/resume`, {
        method: 'POST',
        body: fd,
      });
      const data = await res.json();
      if (!res.ok) {
        setStatusMsg(`Resume upload failed: ${data.detail || 'Upload error'}`);
      } else {
        setStatusMsg(`Resume uploaded: ${data.filename} (${data.resume_pdf_path})`);
        setResumeFile(null);
        if (resumeInputRef.current) resumeInputRef.current.value = '';
        refreshAll();
      }
    } finally {
      setUploadingResume(false);
    }
  };

  const saveInlineProfileField = async (field: keyof ProfileFormState) => {
    setSavingProfile(true);
    try {
      const splitList = (val: string) =>
        val
          .split(',')
          .map((s) => s.trim())
          .filter(Boolean);
      const nextForm = { ...profileForm, [field]: inlineProfileVal };
      const payload = {
        ...(profile || {}),
        full_name: nextForm.full_name.trim(),
        email: nextForm.email.trim(),
        phone: nextForm.phone.trim(),
        total_experience_years: Number(nextForm.total_experience_years) || 0,
        notice_period: nextForm.notice_period.trim(),
        linkedin_url: nextForm.linkedin_url.trim(),
        portfolio_url: nextForm.portfolio_url.trim(),
        github_url: nextForm.github_url.trim(),
        target_roles: splitList(nextForm.target_roles),
        excluded_roles: splitList(nextForm.excluded_roles),
        preferred_locations: splitList(nextForm.preferred_locations),
        salary_min_lpa: Number(nextForm.salary_min_lpa) || 0,
        salary_max_lpa: Number(nextForm.salary_max_lpa) || 0,
        skills: splitList(nextForm.skills),
        summary: nextForm.summary.trim(),
      };
      const res = await fetch(`${API}/api/profile`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) {
        setStatusMsg(`Field update failed: ${data.detail || 'Validation error'}`);
      } else {
        setProfile(data);
        syncProfileForm(data);
        setEditingProfileField(null);
        setStatusMsg(`Updated "${field.replace(/_/g, ' ')}" successfully.`);
      }
    } finally {
      setSavingProfile(false);
    }
  };

  // Filtered & sorted lists
  const filteredJobs = useMemo(() => {
    const q = discSearch.trim().toLowerCase();
    const filtered = jobs.filter((j) => {
      if (!inDateRange(j.created_date, discFrom, discTo)) return false;
      if (discEligibility !== 'all' && (j.eligibility_status || '').toUpperCase() !== discEligibility) return false;
      const sc = Number(j.match_score ?? -1);
      if (discScoreFilter === 'gt6' && !(sc > 6.0)) return false;
      if (discScoreFilter === 'gt7' && !(sc > 7.0)) return false;
      if (discScoreFilter === 'gt8' && !(sc > 8.0)) return false;
      if (discScoreFilter === 'lt6' && !(sc >= 0 && sc <= 6.0)) return false;
      if (q) {
        const hay =
          discSearchCat === 'company'
            ? j.company || ''
            : discSearchCat === 'role'
            ? j.job_title || ''
            : j.job_source || '';
        if (!hay.toLowerCase().includes(q)) return false;
      }
      return true;
    });
    return sortByDate(filtered, (j) => j.created_date, 'desc');
  }, [jobs, discFrom, discTo, discEligibility, discScoreFilter, discSearchCat, discSearch]);

  const filteredApprovals = useMemo(() => {
    const q = appSearch.trim().toLowerCase();
    const jobMap = new Map(jobs.map((j) => [j.job_id, j]));
    const filtered = approvals.filter((a) => {
      if (!inDateRange(a.created_at, appFrom, appTo)) return false;
      if (q) {
        const linked = jobMap.get(a.job_id);
        const hay =
          appSearchCat === 'company'
            ? a.company || linked?.company || ''
            : appSearchCat === 'role'
            ? a.job_title || linked?.job_title || ''
            : linked?.job_source || '';
        if (!hay.toLowerCase().includes(q)) return false;
      }
      return true;
    });
    return sortByDate(filtered, (a) => a.created_at, appSort);
  }, [approvals, jobs, appFrom, appTo, appSort, appSearchCat, appSearch]);

  const filteredApplications = useMemo(() => {
    const q = trackSearch.trim().toLowerCase();
    const filtered = applications.filter((a) => {
      if (!inDateRange(a.application_date, trackFrom, trackTo)) return false;
      if (q) {
        const hay =
          trackSearchCat === 'company'
            ? a.company || ''
            : trackSearchCat === 'role'
            ? a.job_title || ''
            : a.job_source || '';
        if (!hay.toLowerCase().includes(q)) return false;
      }
      return true;
    });
    return sortByDate(filtered, (a) => a.application_date, trackSort);
  }, [applications, trackFrom, trackTo, trackSort, trackSearchCat, trackSearch]);

  const filteredLogs = useMemo(() => {
    const filtered = logs.filter((l) => inDateRange(l.start_time, autoFrom, autoTo));
    return sortByDate(filtered, (l) => l.start_time, autoSort);
  }, [logs, autoFrom, autoTo, autoSort]);

  const selectedApproval = useMemo(() => {
    if (!selectedJob) return undefined;
    return approvals.find((a) => a.job_id === selectedJob.job_id);
  }, [approvals, selectedJob]);

  const scoreAbove6Count = useMemo(
    () => jobs.filter((j) => Number(j.match_score ?? 0) > SCORE_THRESHOLD).length,
    [jobs]
  );

  const funnelData = useMemo(() => {
    const discovered = report.jobs_discovered ?? 0;
    const eligible = report.jobs_eligible ?? 0;
    const above6 = Math.max(scoreAbove6Count, report.jobs_above_7 ?? 0);
    const appliedOrSent = (report.emails_approved_and_sent ?? 0) + (report.jobs_applied ?? 0);
    const maxVal = Math.max(discovered, 1);
    return [
      { label: 'Discovered', count: discovered, pct: 100, tab: 'discovery' as Page },
      { label: 'Eligible', count: eligible, pct: Math.round((eligible / maxVal) * 100), tab: 'apply_links' as Page },
      { label: 'Score > 6.0', count: above6, pct: Math.round((above6 / maxVal) * 100), tab: 'discovery' as Page },
      { label: 'Applied / Sent', count: appliedOrSent, pct: Math.round((appliedOrSent / maxVal) * 100), tab: 'tracker' as Page },
    ];
  }, [report]);

  const sourceEntries = useMemo(() => {
    const entries = Object.entries(report.source_breakdown || {});
    entries.sort((a, b) => b[1] - a[1]);
    return entries;
  }, [report]);

  const maxSourceCount = useMemo(() => {
    return Math.max(1, ...sourceEntries.map(([, c]) => c));
  }, [sourceEntries]);

  const eligibilityStats = useMemo(() => {
    const counts = { ACCEPT: 0, REVIEW: 0, REJECT: 0 };
    jobs.forEach((j) => {
      const k = (j.eligibility_status || '').toUpperCase();
      if (k === 'ACCEPT') counts.ACCEPT++;
      else if (k === 'REVIEW') counts.REVIEW++;
      else if (k === 'REJECT') counts.REJECT++;
    });
    return [
      { label: 'Accept', value: counts.ACCEPT, color: '#10b981' },
      { label: 'Review', value: counts.REVIEW, color: '#f59e0b' },
      { label: 'Reject', value: counts.REJECT, color: '#ef4444' },
    ];
  }, [jobs]);

  const sourceDonutStats = useMemo(() => {
    const palette = ['#0284c7', '#6366f1', '#10b981', '#f59e0b', '#ec4899', '#64748b'];
    const entries = sourceEntries.slice(0, 6);
    return entries.map(([label, value], i) => ({
      label,
      value,
      color: palette[i % palette.length],
    }));
  }, [sourceEntries]);

  const scoreBuckets = useMemo(() => {
    const buckets = [
      { label: '0–4', count: 0, color: '#cbd5e1' },
      { label: '4–6', count: 0, color: '#94a3b8' },
      { label: '6–8', count: 0, color: '#0284c7' },
      { label: '8–10', count: 0, color: '#10b981' },
    ];
    jobs.forEach((j) => {
      if (j.match_score === null || j.match_score === undefined) return;
      const s = Number(j.match_score);
      if (Number.isNaN(s)) return;
      if (s < 4) buckets[0].count++;
      else if (s <= 6) buckets[1].count++;
      else if (s <= 8) buckets[2].count++;
      else buckets[3].count++;
    });
    return buckets;
  }, [jobs]);

  const trendSeries = useMemo(() => {
    const byDay = new Map<string, { jobs: number; apps: number }>();
    const add = (iso: string | undefined, key: 'jobs' | 'apps') => {
      if (!iso) return;
      const d = new Date(iso);
      if (Number.isNaN(d.getTime())) return;
      const day = d.toISOString().slice(0, 10);
      const cur = byDay.get(day) || { jobs: 0, apps: 0 };
      cur[key]++;
      byDay.set(day, cur);
    };
    jobs.forEach((j) => add(j.created_date, 'jobs'));
    applications.forEach((a) => add(a.application_date, 'apps'));
    return Array.from(byDay.entries())
      .sort(([a], [b]) => a.localeCompare(b))
      .slice(-10)
      .map(([day, vals]) => ({ day: day.slice(5), ...vals }));
  }, [jobs, applications]);

  const renderDonutSvg = (items: { label: string; value: number; color: string }[], centerLabel: string) => {
    const total = items.reduce((s, i) => s + i.value, 0);
    const radius = 52;
    const stroke = 18;
    const circ = 2 * Math.PI * radius;
    let offset = 0;
    return (
      <div className="donut-wrap">
        <svg viewBox="0 0 140 140" className="donut-svg" aria-label={centerLabel}>
          <circle cx="70" cy="70" r={radius} fill="none" stroke="#e2e8f0" strokeWidth={stroke} />
          {total > 0 &&
            items
              .filter((i) => i.value > 0)
              .map((item) => {
                const dash = (item.value / total) * circ;
                const el = (
                  <circle
                    key={item.label}
                    cx="70"
                    cy="70"
                    r={radius}
                    fill="none"
                    stroke={item.color}
                    strokeWidth={stroke}
                    strokeDasharray={`${dash} ${circ - dash}`}
                    strokeDashoffset={-offset}
                    transform="rotate(-90 70 70)"
                  />
                );
                offset += dash;
                return el;
              })}
          <text x="70" y="66" textAnchor="middle" className="donut-total">{total}</text>
          <text x="70" y="83" textAnchor="middle" className="donut-sub">{centerLabel}</text>
        </svg>
        <div className="donut-legend">
          {items.map((item) => (
            <div key={item.label} className="legend-item">
              <span className="legend-dot" style={{ background: item.color }} />
              <span className="legend-label">{item.label}</span>
              <strong className="legend-val">
                {item.value} ({total > 0 ? Math.round((item.value / total) * 100) : 0}%)
              </strong>
            </div>
          ))}
        </div>
      </div>
    );
  };

  const renderTrendLineSvg = () => {
    if (trendSeries.length === 0) return <p className="label">No time-series data yet.</p>;
    const w = 420;
    const h = 155;
    const padX = 28;
    const padY = 18;
    const maxVal = Math.max(...trendSeries.map((d) => Math.max(d.jobs, d.apps)), 1);
    const stepX = trendSeries.length > 1 ? (w - padX * 2) / (trendSeries.length - 1) : 0;
    const toPt = (idx: number, val: number) => ({
      x: padX + (trendSeries.length > 1 ? idx * stepX : (w - padX * 2) / 2),
      y: h - padY - (val / maxVal) * (h - padY * 2),
    });
    const jobPts = trendSeries.map((d, i) => toPt(i, d.jobs));
    const appPts = trendSeries.map((d, i) => toPt(i, d.apps));
    const toLine = (pts: { x: number; y: number }[]) => pts.map((p) => `${p.x},${p.y}`).join(' ');
    const jobArea =
      jobPts.length > 0
        ? `M ${jobPts[0].x},${h - padY} ` + jobPts.map((p) => `L ${p.x},${p.y}`).join(' ') + ` L ${jobPts[jobPts.length - 1].x},${h - padY} Z`
        : '';

    return (
      <div>
        <svg viewBox={`0 0 ${w} ${h}`} className="trend-svg" aria-label="Discovery and Application Trend">
          <defs>
            <linearGradient id="jpAreaGrad" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="#0284c7" stopOpacity="0.28" />
              <stop offset="100%" stopColor="#0284c7" stopOpacity="0.02" />
            </linearGradient>
          </defs>
          {[0, 0.5, 1].map((t) => {
            const y = h - padY - t * (h - padY * 2);
            return <line key={t} x1={padX} y1={y} x2={w - padX} y2={y} stroke="#e2e8f0" strokeDasharray="3 3" />;
          })}
          {jobArea && <path d={jobArea} fill="url(#jpAreaGrad)" />}
          <polyline fill="none" stroke="#0284c7" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" points={toLine(jobPts)} />
          <polyline fill="none" stroke="#10b981" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" points={toLine(appPts)} />
          {jobPts.map((p, i) => (
            <circle key={`j-${i}`} cx={p.x} cy={p.y} r="3.2" fill="#0284c7">
              <title>{`${trendSeries[i].day}: ${trendSeries[i].jobs} discovered`}</title>
            </circle>
          ))}
          {appPts.map((p, i) => (
            <circle key={`a-${i}`} cx={p.x} cy={p.y} r="3" fill="#10b981">
              <title>{`${trendSeries[i].day}: ${trendSeries[i].apps} applied`}</title>
            </circle>
          ))}
          {trendSeries.map((d, i) => (
            <text key={`lbl-${i}`} x={jobPts[i].x} y={h - 3} textAnchor="middle" className="trend-axis-label">
              {d.day}
            </text>
          ))}
        </svg>
        <div className="trend-legend">
          <span><span className="legend-dot" style={{ background: '#0284c7' }} /> Discovered</span>
          <span><span className="legend-dot" style={{ background: '#10b981' }} /> Applied</span>
        </div>
      </div>
    );
  };

  const navItems: [Page, string, number | undefined][] = [
    ['dashboard', 'Dashboard', undefined],
    ['discovery', 'Job Discovery', jobs.length || undefined],
    ['details', 'Job Details', undefined],
    ['apply_links', 'Apply Link Area', applyLinks.length || undefined],
    ['approvals', 'Approval Center', approvals.filter((a) => normalizeApprovalStatus(a.approval_status) === 'Waiting for approval').length || undefined],
    ['tracker', 'Application Tracker', applications.length || undefined],
    ['automation', 'Automation Control', logs.length || undefined],
    ['profile', 'Profile Settings', undefined],
  ];

  useEffect(() => {
    _onUnauthorized = () => setAuthRequired(true);
    _onWakeStatus = setStatusMsg;
    return () => {
      _onUnauthorized = null;
      _onWakeStatus = null;
    };
  }, []);

  const handleLogout = async () => {
    setLoggingOut(true);
    try {
      await clearAllBrowserSessionData();
    } finally {
      setReport({});
      setJobs([]);
      setApplyLinks([]);
      setApprovals([]);
      setApplications([]);
      setLogs([]);
      setProfile(null);
      setProfileForm(EMPTY_PROFILE_FORM);
      setSelectedJob(null);
      setSavedScrollY(0);
      setHrContacts([]);
      setWatchlist([]);
      setSnovUsage(null);
      setCustomQuizTopics([]);
      setAutoQuizTopics([]);
      setUsingCache(false);
      setAppLoading(false);
      setStatusMsg('');
      setAutomationRunning(false);
      setLiUrl('');
      setLiText('');
      setLiBulkText('');
      setLiBulkRows([]);
      setLiBulkResults([]);
      setLiBulkProgress({ done: 0, total: 0, accepted: 0, review: 0, rejected: 0, failed: 0 });
      setEditingJobId(null);
      setEditRecipient('');
      setEditSubject('');
      setEditBody('');
      setEditingHrId(null);
      setEditingProfileField(null);
      setInlineProfileVal('');
      setShowFullProfileForm(false);
      setResumeFile(null);
      setAdminInput('');
      setAuthError('');
      setMobileMenuOpen(false);
      setPage('dashboard');
      setLogoutMsg('You have been logged out. All session data and browser cache have been cleared.');
      setLoggingOut(false);
      setAuthRequired(true);
    }
  };

  const handleAdminLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    const token = adminInput.trim();
    if (!token) {
      setAuthError('Enter your admin password.');
      return;
    }
    setAuthError('');
    setLogoutMsg('');
    localStorage.setItem(TOKEN_KEY, token);
    const probe = await _origFetch(`${API}/api/profile`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (probe.status === 401) {
      localStorage.removeItem(TOKEN_KEY);
      setAuthError('Invalid admin password.');
      return;
    }
    setAdminInput('');
    setAuthRequired(false);
    window.location.reload();
  };

  if (authRequired) {
    return (
      <div style={{ minHeight: '100vh', display: 'flex', alignItems: 'center', justifyContent: 'center', padding: '1.5rem' }}>
        <form onSubmit={handleAdminLogin} className="card" style={{ maxWidth: 380, width: '100%' }}>
          <div className="brand" style={{ marginBottom: '0.75rem' }}>
            <span className="brand-dot" />
            JobPilot AI
          </div>
          {logoutMsg && (
            <div className="logout-notice" role="status">
              {logoutMsg}
            </div>
          )}
          <p className="subtitle" style={{ marginBottom: '1rem' }}>Enter your admin password to unlock the dashboard.</p>
          <input
            type="password"
            placeholder="Admin password"
            value={adminInput}
            onChange={(e) => setAdminInput(e.target.value)}
            autoFocus
            style={{ width: '100%', marginBottom: '0.75rem' }}
          />
          {authError && <p style={{ color: '#ef4444', marginBottom: '0.75rem', fontSize: '0.9rem' }}>{authError}</p>}
          <button type="submit" className="btn primary" style={{ width: '100%' }}>
            Unlock Dashboard
          </button>
        </form>
      </div>
    );
  }

  return (
    <>
      <header className="mobile-header">
        <div className="brand">
          <span className="brand-dot" />
          JobPilot AI
        </div>
        <button
          className="hamburger-btn"
          aria-label="Toggle navigation menu"
          onClick={() => setMobileMenuOpen((v) => !v)}
        >
          ☰
        </button>
      </header>

      <div className={`sidebar-backdrop ${mobileMenuOpen ? 'open' : ''}`} onClick={() => setMobileMenuOpen(false)} />

      <div className="layout">
        <aside className={`sidebar ${mobileMenuOpen ? 'open' : ''}`}>
          <div className="brand-row">
            <div className="brand">
              <span className="brand-dot" />
              JobPilot AI
            </div>
            <button className="mobile-close-btn" aria-label="Close menu" onClick={() => setMobileMenuOpen(false)}>
              ✕
            </button>
          </div>

          {navItems.map(([key, label, count]) => (
            <button
              key={key}
              className={`nav-btn ${page === key ? 'active' : ''}`}
              onClick={() => navigateTo(key)}
            >
              <span>{label}</span>
              {count !== undefined && <span className="nav-count">{count}</span>}
            </button>
          ))}

          {automationRunning && (
            <div className="automation-running-badge" role="status" aria-live="polite">
              <span className="automation-pulse-dot" />
              <span>Automation Running</span>
            </div>
          )}

          <div className="sidebar-footer">
            <div>
              <strong>{profile?.full_name || 'Candidate'}</strong>
            </div>
            <div>AI Job Assistant · Live Sync</div>
            <button
              type="button"
              className="btn sm logout-btn"
              onClick={handleLogout}
              disabled={loggingOut}
            >
              {loggingOut ? 'Clearing session…' : 'Log Out'}
            </button>
          </div>
        </aside>

        <main className="main">
          {appLoading && (
            <div className="app-loader-overlay" role="status" aria-live="polite">
              <div className="app-spinner" />
              <div className="app-loader-text">Loading JobPilot AI…</div>
            </div>
          )}

          {statusMsg && page !== 'dashboard' && (
            <div className="status-popover status-popover-inline" role="status">
              <span className="status-popover-text">{statusMsg}</span>
              <button
                type="button"
                className="status-popover-close"
                aria-label="Close message"
                onClick={() => setStatusMsg('')}
              >
                ×
              </button>
            </div>
          )}

          {page === 'dashboard' && (
            <>
              <div className="page-header">
                <div>
                  <h2>Analytics Dashboard</h2>
                  <p className="subtitle">Click any KPI, funnel stage, source, or activity item to jump straight to its workflow.</p>
                </div>
                <div className="header-actions-col">
                  {statusMsg && (
                    <div className="status-popover" role="status">
                      <span className="status-popover-text">{statusMsg}</span>
                      <button
                        type="button"
                        className="status-popover-close"
                        aria-label="Close message"
                        onClick={() => setStatusMsg('')}
                      >
                        ×
                      </button>
                    </div>
                  )}
                  <button className="btn" onClick={refreshAll}>Refresh Metrics</button>
                </div>
              </div>

              <div className="grid">
                <button className="card kpi-card" onClick={() => navigateTo('discovery')}>
                  <div className="kpi-top">
                    <span className="label">Jobs Discovered</span>
                    <span className="kpi-link-hint">View →</span>
                  </div>
                  <div className="metric">{report.jobs_discovered ?? 0}</div>
                </button>

                <button className="card kpi-card" onClick={() => navigateTo('apply_links')}>
                  <div className="kpi-top">
                    <span className="label">Eligible Jobs</span>
                    <span className="kpi-link-hint">Apply Area →</span>
                  </div>
                  <div className="metric">{report.jobs_eligible ?? 0}</div>
                </button>

                <button className="card kpi-card" onClick={() => navigateTo('discovery')}>
                  <div className="kpi-top">
                    <span className="label">Score &gt; 6.0</span>
                    <span className="kpi-link-hint">Top Matches →</span>
                  </div>
                  <div className="metric">{Math.max(scoreAbove6Count, report.jobs_above_7 ?? 0)}</div>
                </button>

                <button className="card kpi-card" onClick={() => navigateTo('approvals')}>
                  <div className="kpi-top">
                    <span className="label">Pending Approvals</span>
                    <span className="kpi-link-hint">Review →</span>
                  </div>
                  <div className="metric">{report.pending_approvals ?? 0}</div>
                </button>

                <button className="card kpi-card" onClick={() => navigateTo('approvals')}>
                  <div className="kpi-top">
                    <span className="label">Emails Sent</span>
                    <span className="kpi-link-hint">Approvals →</span>
                  </div>
                  <div className="metric">{report.emails_approved_and_sent ?? 0}</div>
                </button>

                <button className="card kpi-card" onClick={() => navigateTo('tracker')}>
                  <div className="kpi-top">
                    <span className="label">Applied / Runs</span>
                    <span className="kpi-link-hint">Tracker →</span>
                  </div>
                  <div className="metric">{report.jobs_applied ?? 0}</div>
                  <div className="label" style={{ marginTop: '0.2rem' }}>
                    {report.automation_runs ?? 0} runs · {report.jobs_rejected ?? 0} rejected
                  </div>
                </button>

                <button className="card kpi-card" onClick={() => navigateTo('discovery')}>
                  <div className="kpi-top">
                    <span className="label">HR Contacts Found</span>
                    <span className="kpi-link-hint">{report.contact_discovery_success_rate ?? 0}% Rate →</span>
                  </div>
                  <div className="metric">{report.hr_contacts_found ?? 0}</div>
                  <div className="label" style={{ marginTop: '0.2rem' }}>
                    {report.verified_hr_contacts ?? 0} verified · {report.unverified_hr_emails ?? 0} unverified · {report.hr_contacts_not_found ?? 0} not found
                  </div>
                </button>
              </div>

              <div className="analytics-grid">
                <div className="card">
                  <div className="section-title">
                    <span>Eligibility Breakdown</span>
                    <span className="label">Donut Chart</span>
                  </div>
                  {renderDonutSvg(eligibilityStats, 'Jobs')}
                </div>

                <div className="card">
                  <div className="section-title">
                    <span>Jobs by Source</span>
                    <span className="label">Pie / Donut</span>
                  </div>
                  {sourceDonutStats.length === 0 ? (
                    <p className="label">No discovered sources yet.</p>
                  ) : (
                    renderDonutSvg(sourceDonutStats, 'Sources')
                  )}
                </div>

                <div className="card">
                  <div className="section-title">
                    <span>Discovery &amp; Application Trend</span>
                    <span className="label">Line Graph</span>
                  </div>
                  {renderTrendLineSvg()}
                </div>

                <div className="card">
                  <div className="section-title">
                    <span>Score Distribution</span>
                    <span className="label">Alert Zone &gt; 6.0</span>
                  </div>
                  <div className="score-bars">
                    {scoreBuckets.map((b) => {
                      const maxB = Math.max(...scoreBuckets.map((x) => x.count), 1);
                      const pct = Math.round((b.count / maxB) * 100);
                      return (
                        <div key={b.label} className="score-bar-col">
                          <span className="score-bar-count">{b.count}</span>
                          <div className="score-bar-track">
                            <div
                              className="score-bar-fill"
                              style={{ height: `${Math.max(b.count > 0 ? 8 : 0, pct)}%`, background: b.color }}
                            />
                          </div>
                          <span className="score-bar-label">{b.label}</span>
                        </div>
                      );
                    })}
                  </div>
                </div>
              </div>

              <div className="analytics-grid">
                <div className="card">
                  <div className="section-title">
                    <span>Application Funnel</span>
                    <span className="label">Conversion Pipeline</span>
                  </div>
                  <div className="funnel-list">
                    {funnelData.map((stage) => (
                      <button key={stage.label} className="funnel-row" onClick={() => navigateTo(stage.tab)}>
                        <div className="funnel-meta">
                          <span>{stage.label}</span>
                          <span>
                            {stage.count} ({stage.pct}%)
                          </span>
                        </div>
                        <div className="bar-track">
                          <div className="bar-fill" style={{ width: `${Math.min(100, Math.max(stage.count > 0 ? 6 : 0, stage.pct))}%` }} />
                        </div>
                      </button>
                    ))}
                  </div>
                </div>

                <div className="card">
                  <div className="section-title">
                    <span>Source Breakdown</span>
                    <span className="label">By Feed / Intake</span>
                  </div>
                  {sourceEntries.length === 0 ? (
                    <p className="label">No discovered sources yet. Run discovery or paste a LinkedIn post.</p>
                  ) : (
                    <div className="source-list">
                      {sourceEntries.map(([src, count]) => {
                        const pct = Math.round((count / maxSourceCount) * 100);
                        return (
                          <button key={src} className="source-row" onClick={() => navigateTo('discovery')}>
                            <div className="funnel-meta">
                              <span>{src}</span>
                              <span>{count}</span>
                            </div>
                            <svg width="100%" height="10" aria-label={`${src}: ${count}`}>
                              <rect x="0" y="1" width="100%" height="8" rx="4" fill="#e2e8f0" />
                              <rect x="0" y="1" width={`${Math.max(4, pct)}%`} height="8" rx="4" fill="#0284c7" />
                            </svg>
                          </button>
                        );
                      })}
                    </div>
                  )}
                </div>
              </div>

              <div className="card">
                <div className="section-title">
                  <span>Recent Activity</span>
                  <span className="label">Latest Events</span>
                </div>
                {!report.recent_activity || report.recent_activity.length === 0 ? (
                  <p className="label">No recent activity logged yet.</p>
                ) : (
                  <div className="activity-list">
                    {report.recent_activity.map((item, idx) => (
                      <button
                        key={`${item.job_id || item.title}-${idx}`}
                        className="activity-item"
                        onClick={() => {
                          if (item.job_id) {
                            const matched = jobs.find((j) => j.job_id === item.job_id);
                            if (matched && normalizeTab(item.tab) === 'details') {
                              viewJobDetails(matched);
                              return;
                            }
                            if (matched) setSelectedJob(matched);
                          }
                          navigateTo(normalizeTab(item.tab));
                        }}
                      >
                        <div>
                          <div style={{ fontWeight: 600, fontSize: '0.88rem' }}>{item.title}</div>
                          {item.detail && <div className="label">{item.detail}</div>}
                        </div>
                        <div style={{ textAlign: 'right', flexShrink: 0 }}>
                          {item.type && <span className="badge neutral">{item.type}</span>}
                          <div className="label" style={{ marginTop: '0.2rem' }}>{formatFetchedTime(item.timestamp)}</div>
                        </div>
                      </button>
                    ))}
                  </div>
                )}
              </div>
            </>
          )}

          {page === 'discovery' && (
            <>
              <div className="page-header">
                <div>
                  <h2>Job Discovery &amp; LinkedIn Intake</h2>
                  <p className="subtitle">Latest-first feed with automatic Viewed &amp; Mail workflow tracking.</p>
                </div>
              </div>

              <div className="card" style={{ marginBottom: '1rem' }}>
                <div className="section-title" style={{ flexWrap: 'wrap', gap: '0.5rem' }}>
                  <span>Automation 1: LinkedIn Hiring Post Intake</span>
                  <div className="tab-pills">
                    <button
                      type="button"
                      className={`btn sm ${liMode === 'single' ? 'primary' : ''}`}
                      onClick={() => setLiMode('single')}
                    >
                      Single Post
                    </button>
                    <button
                      type="button"
                      className={`btn sm ${liMode === 'upload' ? 'primary' : ''}`}
                      onClick={() => setLiMode('upload')}
                    >
                      Upload Excel / CSV
                    </button>
                    <button
                      type="button"
                      className={`btn sm ${liMode === 'gemini' ? 'primary' : ''}`}
                      onClick={() => setLiMode('gemini')}
                    >
                      Paste from Gemini
                    </button>
                  </div>
                </div>

                {liMode === 'single' && (
                  <>
                    <input placeholder="https://www.linkedin.com/posts/... (optional)" value={liUrl} onChange={(e) => setLiUrl(e.target.value)} />
                    <textarea rows={4} placeholder="Paste LinkedIn post text..." value={liText} onChange={(e) => setLiText(e.target.value)} />
                    <button className="btn primary" onClick={submitLinkedIn}>Evaluate &amp; Save</button>
                  </>
                )}

                {liMode === 'upload' && (
                  <>
                    <p className="label" style={{ marginTop: 0 }}>
                      Upload a 2-column <code>.xlsx</code> or <code>.csv</code> file (<strong>Column 1:</strong> LinkedIn URL, <strong>Column 2:</strong> Post Description).
                    </p>
                    <div className="actions-row" style={{ flexWrap: 'wrap', marginBottom: '0.75rem' }}>
                      <input
                        ref={bulkFileRef}
                        type="file"
                        accept=".xlsx,.xlsm,.csv,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                        style={{ width: 'auto', margin: 0 }}
                        onChange={(e) => handleBulkFileUpload(e.target.files?.[0] || null)}
                      />
                      <button type="button" className="btn sm" onClick={downloadSampleCsv}>Download Sample CSV</button>
                      <button
                        type="button"
                        className="btn primary"
                        disabled={liBulkRunning || liBulkRows.length === 0}
                        onClick={() => runBulkLinkedInIntake(liBulkRows)}
                      >
                        {liBulkRunning ? 'Processing...' : `Analyze & Import All (${liBulkRows.length})`}
                      </button>
                    </div>
                  </>
                )}

                {liMode === 'gemini' && (
                  <>
                    <p className="label" style={{ marginTop: 0 }}>
                      Paste a <strong>JSON array</strong> (<code>[&#123;&quot;description&quot;:&quot;...&quot;&#125;]</code> or with <code>&quot;url&quot;</code>), <strong>CSV</strong>, or copied table straight from <strong>Ask Gemini in Chrome</strong>.
                    </p>
                    <textarea
                      rows={5}
                      placeholder='[{"url": "https://www.linkedin.com/posts/...", "description": "Hiring .NET Developer..."}]'
                      value={liBulkText}
                      onChange={(e) => {
                        const val = e.target.value;
                        setLiBulkText(val);
                        setLiBulkRows(parseGeminiBulkInput(val));
                      }}
                    />
                    <div className="actions-row">
                      <button
                        type="button"
                        className="btn primary"
                        disabled={liBulkRunning || liBulkRows.length === 0}
                        onClick={() => runBulkLinkedInIntake(liBulkRows)}
                      >
                        {liBulkRunning ? 'Processing...' : `Analyze & Import (${liBulkRows.length} detected)`}
                      </button>
                      {liBulkText && (
                        <button
                          type="button"
                          className="btn sm"
                          disabled={liBulkRunning}
                          onClick={() => { setLiBulkText(''); setLiBulkRows([]); setLiBulkResults([]); }}
                        >
                          Clear
                        </button>
                      )}
                    </div>
                  </>
                )}

                {(liBulkRunning || liBulkProgress.total > 0) && (
                  <div className="bulk-progress-wrap">
                    <div className="funnel-meta" style={{ marginBottom: '0.35rem' }}>
                      <span>
                        <strong>{liBulkRunning ? 'Analyzing & saving posts…' : 'Bulk processing complete'}</strong>{' '}
                        ({liBulkProgress.done} / {liBulkProgress.total})
                      </span>
                      <span>
                        {liBulkProgress.total > 0
                          ? Math.round((liBulkProgress.done / liBulkProgress.total) * 100)
                          : 0}%
                      </span>
                    </div>
                    <div className="bar-track" style={{ height: '10px' }}>
                      <div
                        className="bar-fill"
                        style={{
                          width: `${liBulkProgress.total > 0 ? Math.round((liBulkProgress.done / liBulkProgress.total) * 100) : 0}%`,
                        }}
                      />
                    </div>
                    <div className="label" style={{ marginTop: '0.4rem' }}>
                      ✅ Accepted: <strong>{liBulkProgress.accepted}</strong> · ⚠️ Review: <strong>{liBulkProgress.review}</strong> · ⛔ Rejected: <strong>{liBulkProgress.rejected}</strong> · ❌ Failed: <strong>{liBulkProgress.failed}</strong>
                    </div>
                    {liBulkResults.length > 0 && (
                      <div className="bulk-results-log">
                        {liBulkResults.map((res, idx) => (
                          <div key={`${res.url}-${idx}`} className="bulk-result-row">
                            <span className={`badge ${badgeToneClass(res.status)}`}>{res.status}</span>
                            <span className="bulk-result-url">{res.url}</span>
                            <span className="label">
                              {res.score !== null && res.score !== undefined ? `${res.score}/10` : ''} {res.detail || ''}
                            </span>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>

              <div className="toolbar">
                <div className="filter-group">
                  <div className="field-inline">
                    <label>Search In</label>
                    <select value={discSearchCat} onChange={(e) => setDiscSearchCat(e.target.value as SearchCategory)}>
                      <option value="company">Company</option>
                      <option value="role">Role</option>
                      <option value="source">Source</option>
                    </select>
                  </div>
                  <div className="field-inline">
                    <label>Search</label>
                    <input
                      type="text"
                      placeholder={`Search ${discSearchCat}...`}
                      value={discSearch}
                      onChange={(e) => setDiscSearch(e.target.value)}
                    />
                  </div>
                  <div className="field-inline">
                    <label>Eligibility</label>
                    <select value={discEligibility} onChange={(e) => setDiscEligibility(e.target.value)}>
                      <option value="all">All</option>
                      <option value="ACCEPT">Accept</option>
                      <option value="REVIEW">Review</option>
                      <option value="REJECT">Reject</option>
                    </select>
                  </div>
                  <div className="field-inline">
                    <label>Score</label>
                    <select value={discScoreFilter} onChange={(e) => setDiscScoreFilter(e.target.value)}>
                      <option value="all">All</option>
                      <option value="gt8">&gt; 8.0</option>
                      <option value="gt7">&gt; 7.0</option>
                      <option value="gt6">&gt; 6.0</option>
                      <option value="lt6">≤ 6.0</option>
                    </select>
                  </div>
                  <div className="field-inline">
                    <label>From (Date)</label>
                    <input type="date" value={discFrom} onChange={(e) => setDiscFrom(e.target.value)} />
                  </div>
                  <div className="field-inline">
                    <label>To (Date)</label>
                    <input type="date" value={discTo} onChange={(e) => setDiscTo(e.target.value)} />
                  </div>
                  {(discFrom || discTo || discSearch || discEligibility !== 'all' || discScoreFilter !== 'all') && (
                    <button
                      className="btn sm"
                      onClick={() => {
                        setDiscFrom('');
                        setDiscTo('');
                        setDiscSearch('');
                        setDiscEligibility('all');
                        setDiscScoreFilter('all');
                      }}
                    >
                      Clear
                    </button>
                  )}
                </div>
                <span className="label">Showing {filteredJobs.length} of {jobs.length} jobs (Latest first)</span>
              </div>

              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Company</th>
                      <th>Role</th>
                      <th>Source</th>
                      <th>Fetched</th>
                      <th>Eligibility</th>
                      <th>Score</th>
                      <th>Action Performed</th>
                      <th>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredJobs.length === 0 ? (
                      <tr><td colSpan={8} style={{ textAlign: 'center', color: '#64748b' }}>No jobs match the selected range.</td></tr>
                    ) : (
                      filteredJobs.map((j) => {
                        const actionLabel = j.action_performed || 'New';
                        return (
                          <tr key={j.job_id}>
                            <td><strong>{j.company}</strong></td>
                            <td>{j.job_title}</td>
                            <td>{j.job_source}</td>
                            <td>{formatFetchedTime(j.created_date)}</td>
                            <td><span className={`badge ${badgeToneClass(j.eligibility_status)}`}>{j.eligibility_status}</span></td>
                            <td>{j.match_score ?? '-'}</td>
                            <td><span className={`badge ${badgeToneClass(actionLabel)}`}>{actionLabel}</span></td>
                            <td>
                              <div className="actions-row">
                                <button className="btn sm" onClick={() => viewJobDetails(j)}>View</button>
                                {j.has_hr_contact !== false ? (
                                  <button
                                    className="btn sm primary"
                                    disabled={Boolean(busyJobs[j.job_id])}
                                    onClick={() => sendToTelegramApproval(j.job_id)}
                                  >
                                    {busyJobs[j.job_id] ? 'Sending…' : 'Draft & Telegram'}
                                  </button>
                                ) : (
                                  <button
                                    className="btn sm"
                                    onClick={() => updateApplyStatus(j.job_id, 'Apply button clicked', j.source_url)}
                                  >
                                    Apply Link
                                  </button>
                                )}
                              </div>
                            </td>
                          </tr>
                        );
                      })
                    )}
                  </tbody>
                </table>
              </div>
            </>
          )}

          {page === 'details' && (
            <>
              <div className="page-header">
                <div>
                  <h2>Job Details</h2>
                  <p className="subtitle">Full job description, HR contact status, and email / cover letter workflow.</p>
                </div>
                <button className="btn" onClick={backToDiscovery}>← Back to Job Discovery</button>
              </div>

              {!selectedJob ? (
                <div className="card">
                  <p style={{ margin: 0 }}>Select a job from Job Discovery or Apply Link Area to inspect details.</p>
                </div>
              ) : (
                <>
                  <div className="card" style={{ marginBottom: '1.1rem' }}>
                    <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', gap: '0.75rem', alignItems: 'center' }}>
                      <h3 style={{ margin: 0 }}>{selectedJob.job_title} — {selectedJob.company}</h3>
                      <div className="actions-row">
                        <span className={`badge ${badgeToneClass(selectedJob.action_performed || 'Viewed')}`}>
                          {selectedJob.action_performed || 'Viewed'}
                        </span>
                        {selectedJob.apply_status && (
                          <span className={`badge ${badgeToneClass(selectedJob.apply_status)}`}>{selectedJob.apply_status}</span>
                        )}
                      </div>
                    </div>

                    <p style={{ marginTop: '0.75rem' }}>
                      <strong>Location:</strong> {selectedJob.job_location || 'Unspecified'} |{' '}
                      <strong>Score:</strong> {selectedJob.match_score ?? 'N/A'}/10 |{' '}
                      <strong>Fetched:</strong> {formatFetchedTime(selectedJob.created_date)}
                    </p>
                    <p><strong>AI Explanation:</strong> {selectedJob.ai_explanation || '-'}</p>
                    <p>
                      <strong>Source:</strong>{' '}
                      {selectedJob.source_url ? (
                        <a href={selectedJob.source_url} target="_blank" rel="noreferrer">{selectedJob.source_url}</a>
                      ) : (
                        <span className="label">Manual / Description only (no URL)</span>
                      )}
                    </p>
                    <pre className="pre-box">{selectedJob.job_description}</pre>
                  </div>

                  {(() => {
                    const hr = hrContacts.find((c) => c.job_id === selectedJob.job_id);
                    const cid = hr?.contact_id || selectedJob.job_id;
                    return (
                      <div className="card">
                        <div className="section-title">
                          <span>HR Contact Intelligence</span>
                          <span className={`badge ${hr?.verification_status === 'Verified' ? 'accept' : 'neutral'}`}>
                            {hr?.verification_status || 'Not Found'}
                          </span>
                        </div>
                        <div className="two-col" style={{ marginBottom: '0.75rem' }}>
                          <div>
                            <p style={{ margin: '0.2rem 0' }}><strong>Recruiter:</strong> {hr?.recruiter_name || 'Not found'}</p>
                            <p style={{ margin: '0.2rem 0' }}><strong>Designation:</strong> {hr?.hr_designation || '-'}</p>
                            <p style={{ margin: '0.2rem 0' }}><strong>HR Email:</strong> {hr?.hr_email || 'HR Contact Not Found'}</p>
                          </div>
                          <div>
                            <p style={{ margin: '0.2rem 0' }}><strong>Company Domain:</strong> {hr?.company_domain || '-'}</p>
                            <p style={{ margin: '0.2rem 0' }}><strong>Source:</strong> {hr?.contact_source || 'None'}</p>
                            <p style={{ margin: '0.2rem 0' }}>
                              <strong>LinkedIn:</strong>{' '}
                              {hr?.linkedin_profile ? (
                                <a href={hr.linkedin_profile} target="_blank" rel="noreferrer">Open Profile</a>
                              ) : '-'}
                            </p>
                          </div>
                        </div>

                        {editingHrId === cid ? (
                          <div style={{ marginBottom: '0.75rem' }}>
                            <div className="two-col">
                              <div>
                                <label className="label">Recruiter Name</label>
                                <input value={hrEditForm.recruiter_name} onChange={(e) => setHrEditForm({ ...hrEditForm, recruiter_name: e.target.value })} />
                                <label className="label">Designation</label>
                                <input value={hrEditForm.hr_designation} onChange={(e) => setHrEditForm({ ...hrEditForm, hr_designation: e.target.value })} />
                                <label className="label">HR Email</label>
                                <input value={hrEditForm.hr_email} onChange={(e) => setHrEditForm({ ...hrEditForm, hr_email: e.target.value })} />
                              </div>
                              <div>
                                <label className="label">Company Domain</label>
                                <input value={hrEditForm.company_domain} onChange={(e) => setHrEditForm({ ...hrEditForm, company_domain: e.target.value })} />
                                <label className="label">LinkedIn Profile URL</label>
                                <input value={hrEditForm.linkedin_profile} onChange={(e) => setHrEditForm({ ...hrEditForm, linkedin_profile: e.target.value })} />
                                <label className="label">Verification Status</label>
                                <select value={hrEditForm.verification_status} onChange={(e) => setHrEditForm({ ...hrEditForm, verification_status: e.target.value })}>
                                  <option value="Verified">Verified</option>
                                  <option value="Unverified">Unverified</option>
                                  <option value="Invalid">Invalid</option>
                                  <option value="Not found">Not found</option>
                                </select>
                              </div>
                            </div>
                            <div className="actions-row">
                              <button className="btn primary" onClick={() => saveHREdit(cid)}>Save Contact</button>
                              <button className="btn" onClick={() => setEditingHrId(null)}>Cancel</button>
                            </div>
                          </div>
                        ) : (
                          <div className="actions-row" style={{ flexWrap: 'wrap' }}>
                            <input
                              style={{ width: '200px', margin: 0 }}
                              placeholder="Company domain (e.g. zoho.com)"
                              value={hrDomainInput}
                              onChange={(e) => setHrDomainInput(e.target.value)}
                            />
                            <button className="btn primary" onClick={() => findHRForJob(selectedJob.job_id)}>Find HR Contact</button>
                            {hr?.hr_email && (
                              <>
                                <button className="btn" onClick={() => verifyHR(cid)}>Verify Email</button>
                                <button
                                  className="btn"
                                  onClick={() => {
                                    navigator.clipboard?.writeText(hr.hr_email);
                                    setStatusMsg(`Copied ${hr.hr_email}`);
                                  }}
                                >
                                  Copy Email
                                </button>
                              </>
                            )}
                            {hr?.linkedin_profile && (
                              <a className="btn" href={hr.linkedin_profile} target="_blank" rel="noreferrer">Open LinkedIn</a>
                            )}
                            <button className="btn" onClick={() => findHRForJob(selectedJob.job_id)}>Refresh Contact</button>
                            {hr && (
                              <button
                                className="btn"
                                onClick={() => {
                                  setEditingHrId(cid);
                                  setHrEditForm({
                                    recruiter_name: hr.recruiter_name || '',
                                    hr_designation: hr.hr_designation || '',
                                    hr_email: hr.hr_email || '',
                                    linkedin_profile: hr.linkedin_profile || '',
                                    company_domain: hr.company_domain || '',
                                    verification_status: hr.verification_status || 'Verified',
                                  });
                                }}
                              >
                                Edit Contact
                              </button>
                            )}
                          </div>
                        )}
                      </div>
                    );
                  })()}

                  {selectedJob.has_hr_contact || selectedApproval ? (
                    <div className="card">
                      <div className="section-title">
                        <span>Generated Mail &amp; Cover Letter Preview</span>
                        {selectedApproval && (
                          <span className={`badge ${badgeToneClass(normalizeApprovalStatus(selectedApproval.approval_status))}`}>
                            {normalizeApprovalStatus(selectedApproval.approval_status)}
                          </span>
                        )}
                      </div>

                      <p className="label" style={{ marginTop: 0 }}>
                        <strong>HR Contact:</strong> {selectedJob.recruiter_name || 'Recruiter'} ({selectedJob.hr_email || selectedApproval?.recipient || 'Verified Contact'})
                        {selectedJob.verification_status ? ` · ${selectedJob.verification_status}` : ''}
                      </p>

                      {!selectedApproval ? (
                        <div style={{ marginTop: '0.75rem' }}>
                          <p className="label">No mail draft generated for this job yet.</p>
                          <button
                            className="btn primary"
                            disabled={Boolean(busyJobs[selectedJob.job_id])}
                            onClick={() => sendToTelegramApproval(selectedJob.job_id)}
                          >
                            {busyJobs[selectedJob.job_id] ? 'Generating…' : 'Generate Mail & Cover Letter Preview'}
                          </button>
                        </div>
                      ) : editingJobId === selectedApproval.job_id ? (
                        <div>
                          <label className="label">Recipient</label>
                          <input value={editRecipient} onChange={(e) => setEditRecipient(e.target.value)} />
                          <label className="label">Subject</label>
                          <input value={editSubject} onChange={(e) => setEditSubject(e.target.value)} />
                          <label className="label">Email Body</label>
                          <textarea rows={7} value={editBody} onChange={(e) => setEditBody(e.target.value)} />
                          <div className="actions-row">
                            <button className="btn primary" onClick={() => saveEditApproval(selectedApproval.job_id)}>Save Changes</button>
                            <button className="btn" onClick={() => setEditingJobId(null)}>Cancel</button>
                          </div>
                        </div>
                      ) : (
                        <>
                          <div className="two-col">
                            <div>
                              <p style={{ margin: '0.25rem 0' }}><strong>To:</strong> {selectedApproval.recipient}</p>
                              <p style={{ margin: '0.25rem 0 0.5rem' }}><strong>Subject:</strong> {selectedApproval.email_subject}</p>
                              <pre className="pre-box">{selectedApproval.email_body}</pre>
                            </div>
                            <div>
                              <p style={{ margin: '0.25rem 0 0.5rem' }}>
                                <strong>Cover Letter Attachment:</strong>{' '}
                                <span className="badge neutral">
                                  Dinesh_Cover_letter.pdf
                                </span>
                              </p>
                              <pre className="pre-box">
                                {selectedApproval.cover_letter_text || 'Cover letter PDF will be attached alongside resume upon send.'}
                              </pre>
                            </div>
                          </div>

                          <div className="actions-row">
                            <button
                              className="btn primary"
                              disabled={Boolean(busyJobs[selectedApproval.job_id])}
                              onClick={() => handleApproveAndSend(selectedApproval)}
                            >
                              {busyJobs[selectedApproval.job_id] ? 'Sending…' : 'Approve & Send Mail'}
                            </button>
                            <button
                              className="btn"
                              disabled={Boolean(busyJobs[selectedApproval.job_id])}
                              onClick={() => startEditApproval(selectedApproval)}
                            >
                              Edit
                            </button>
                            <button
                              className="btn danger"
                              disabled={Boolean(busyJobs[selectedApproval.job_id])}
                              onClick={() => handleApprovalAction(selectedApproval.job_id, 'reject')}
                            >
                              Reject
                            </button>
                          </div>
                        </>
                      )}
                    </div>
                  ) : (
                    <div className="card">
                      <div className="section-title">
                        <span>No HR Contact</span>
                        <span className="badge neutral">Direct Application Required</span>
                      </div>
                      <p className="label" style={{ marginTop: 0 }}>
                        No recruiter or HR email was found for this posting. Use the external application link directly or reject it.
                      </p>
                      <div className="actions-row">
                        <button
                          className="btn primary"
                          onClick={() => updateApplyStatus(selectedJob.job_id, 'Apply button clicked', selectedJob.source_url)}
                        >
                          Apply Link ↗
                        </button>
                        <button
                          className="btn danger"
                          onClick={() => updateApplyStatus(selectedJob.job_id, 'Rejected')}
                        >
                          Reject
                        </button>
                      </div>
                    </div>
                  )}
                </>
              )}
            </>
          )}

          {page === 'apply_links' && (
            <>
              <div className="page-header">
                <div>
                  <h2>Apply Link Area</h2>
                  <p className="subtitle">All eligible &amp; review jobs sorted by match score for quick direct application tracking.</p>
                </div>
              </div>

              <div className="toolbar">
                <div className="pill-tabs">
                  <button className={`pill-tab ${applyHrFilter === 'all' ? 'active' : ''}`} onClick={() => setApplyHrFilter('all')}>
                    All
                  </button>
                  <button className={`pill-tab ${applyHrFilter === 'no_hr' ? 'active' : ''}`} onClick={() => setApplyHrFilter('no_hr')}>
                    No HR Info
                  </button>
                  <button className={`pill-tab ${applyHrFilter === 'with_hr' ? 'active' : ''}`} onClick={() => setApplyHrFilter('with_hr')}>
                    With HR Info
                  </button>
                </div>
                <span className="label">{applyLinks.length} job(s) sorted by score</span>
              </div>

              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Company</th>
                      <th>Role</th>
                      <th>Score</th>
                      <th>HR Info</th>
                      <th>Fetched</th>
                      <th>Status</th>
                      <th>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {applyLinks.length === 0 ? (
                      <tr><td colSpan={7} style={{ textAlign: 'center', color: '#64748b' }}>No jobs found for this filter.</td></tr>
                    ) : (
                      applyLinks.map((j) => {
                        const statusText = j.apply_status || 'Not Applied';
                        return (
                          <tr key={j.job_id}>
                            <td><strong>{j.company}</strong></td>
                            <td>
                              <button
                                className="btn sm"
                                style={{ border: 'none', padding: 0, background: 'transparent', color: '#0284c7', fontWeight: 600 }}
                                onClick={() => viewJobDetails(j)}
                              >
                                {j.job_title}
                              </button>
                            </td>
                            <td><strong>{j.match_score ?? '-'}</strong></td>
                            <td>
                              {j.has_hr_contact ? (
                                <span className="badge success">{j.hr_email || 'With HR Info'}</span>
                              ) : (
                                <span className="badge neutral">No HR Info</span>
                              )}
                            </td>
                            <td>{formatFetchedTime(j.created_date)}</td>
                            <td><span className={`badge ${badgeToneClass(statusText)}`}>{statusText}</span></td>
                            <td>
                              <div className="actions-row">
                                <button
                                  className="btn sm primary"
                                  onClick={() => updateApplyStatus(j.job_id, 'Apply button clicked', j.source_url)}
                                >
                                  Apply Link ↗
                                </button>
                                <button
                                  className="btn sm success"
                                  disabled={statusText === 'Applied'}
                                  onClick={() => updateApplyStatus(j.job_id, 'Applied')}
                                >
                                  Mark Applied
                                </button>
                              </div>
                            </td>
                          </tr>
                        );
                      })
                    )}
                  </tbody>
                </table>
              </div>
            </>
          )}

          {page === 'approvals' && (
            <>
              <div className="page-header">
                <div>
                  <h2>Human Approval Center</h2>
                  <p className="subtitle">Review, edit, approve, and send JD-tailored emails &amp; cover letters.</p>
                </div>
                <button className="btn primary" onClick={syncTelegramClicks}>Sync Telegram Button Clicks</button>
              </div>

              <div className="toolbar">
                <div className="filter-group">
                  <div className="field-inline">
                    <label>Search In</label>
                    <select value={appSearchCat} onChange={(e) => setAppSearchCat(e.target.value as SearchCategory)}>
                      <option value="company">Company</option>
                      <option value="role">Role</option>
                      <option value="source">Source</option>
                    </select>
                  </div>
                  <div className="field-inline">
                    <label>Search</label>
                    <input
                      type="text"
                      placeholder={`Search ${appSearchCat}...`}
                      value={appSearch}
                      onChange={(e) => setAppSearch(e.target.value)}
                    />
                  </div>
                  <div className="field-inline">
                    <label>From (Date)</label>
                    <input type="date" value={appFrom} onChange={(e) => setAppFrom(e.target.value)} />
                  </div>
                  <div className="field-inline">
                    <label>To (Date)</label>
                    <input type="date" value={appTo} onChange={(e) => setAppTo(e.target.value)} />
                  </div>
                  <div className="field-inline">
                    <label>Sort Order</label>
                    <select value={appSort} onChange={(e) => setAppSort(e.target.value as SortOrder)}>
                      <option value="desc">Latest to Oldest</option>
                      <option value="asc">Oldest to Latest</option>
                    </select>
                  </div>
                  {(appFrom || appTo || appSearch) && (
                    <button className="btn sm" onClick={() => { setAppFrom(''); setAppTo(''); setAppSearch(''); }}>Clear</button>
                  )}
                </div>
                <span className="label">{filteredApprovals.length} approval record(s)</span>
              </div>

              {filteredApprovals.length === 0 ? (
                <div className="card"><p style={{ margin: 0 }}>No drafts match the current filter.</p></div>
              ) : (
                filteredApprovals.map((a) => {
                  const clearStatus = normalizeApprovalStatus(a.approval_status);
                  return (
                    <div key={a.job_id} className="card" style={{ marginBottom: '1rem' }}>
                      <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', gap: '0.5rem', alignItems: 'center' }}>
                        <h4 style={{ margin: 0 }}>
                          {a.email_subject}
                          {a.company ? ` — ${a.company}` : ''}
                        </h4>
                        <div className="actions-row">
                          <span className="label">{formatFetchedTime(a.created_at)}</span>
                          <span className={`badge ${badgeToneClass(clearStatus)}`}>{clearStatus}</span>
                        </div>
                      </div>

                      <p style={{ margin: '0.45rem 0' }}>
                        <strong>To:</strong> {a.recipient}
                        {a.job_title ? ` · Role: ${a.job_title}` : ''}
                      </p>

                      {editingJobId === a.job_id ? (
                        <div>
                          <label className="label">Recipient</label>
                          <input value={editRecipient} onChange={(e) => setEditRecipient(e.target.value)} />
                          <label className="label">Subject</label>
                          <input value={editSubject} onChange={(e) => setEditSubject(e.target.value)} />
                          <label className="label">Body</label>
                          <textarea rows={6} value={editBody} onChange={(e) => setEditBody(e.target.value)} />
                          <div className="actions-row">
                            <button className="btn primary" onClick={() => saveEditApproval(a.job_id)}>Save Edit</button>
                            <button className="btn" onClick={() => setEditingJobId(null)}>Cancel</button>
                          </div>
                        </div>
                      ) : (
                        <>
                          <pre className="pre-box">{a.email_body}</pre>
                          {a.cover_letter_text && (
                            <details style={{ marginBottom: '0.85rem' }}>
                              <summary style={{ cursor: 'pointer', fontWeight: 600, fontSize: '0.85rem', color: '#0284c7' }}>
                                Cover Letter Preview ({a.cover_letter_path ? a.cover_letter_path.split(/[/\\]/).pop() : 'PDF Attached'})
                              </summary>
                              <pre className="pre-box">{a.cover_letter_text}</pre>
                            </details>
                          )}
                          <div className="actions-row">
                            <button
                              className="btn primary"
                              disabled={Boolean(busyJobs[a.job_id])}
                              onClick={() => handleApproveAndSend(a)}
                            >
                              {busyJobs[a.job_id] ? 'Sending…' : 'Approve & Send Mail'}
                            </button>
                            <button
                              className="btn"
                              disabled={Boolean(busyJobs[a.job_id])}
                              onClick={() => handleApprovalAction(a.job_id, 'approve')}
                            >
                              {busyJobs[a.job_id] ? 'Working…' : 'Approve'}
                            </button>
                            <button
                              className="btn"
                              disabled={Boolean(busyJobs[a.job_id])}
                              onClick={() => handleApprovalAction(a.job_id, 'send')}
                            >
                              {busyJobs[a.job_id] ? 'Sending…' : 'Send (Dry-Run/Live)'}
                            </button>
                            <button
                              className="btn"
                              disabled={Boolean(busyJobs[a.job_id])}
                              onClick={() => startEditApproval(a)}
                            >
                              Edit
                            </button>
                            <button
                              className="btn danger"
                              disabled={Boolean(busyJobs[a.job_id])}
                              onClick={() => handleApprovalAction(a.job_id, 'reject')}
                            >
                              Reject
                            </button>
                          </div>
                        </>
                      )}
                    </div>
                  );
                })
              )}
            </>
          )}

          {page === 'tracker' && (
            <>
              <div className="page-header">
                <div>
                  <h2>Application Tracker</h2>
                  <p className="subtitle">Synced application &amp; email outcomes sorted latest-first.</p>
                </div>
              </div>

              <div className="toolbar">
                <div className="filter-group">
                  <div className="field-inline">
                    <label>Search In</label>
                    <select value={trackSearchCat} onChange={(e) => setTrackSearchCat(e.target.value as SearchCategory)}>
                      <option value="company">Company</option>
                      <option value="role">Role</option>
                      <option value="source">Source</option>
                    </select>
                  </div>
                  <div className="field-inline">
                    <label>Search</label>
                    <input
                      type="text"
                      placeholder={`Search ${trackSearchCat}...`}
                      value={trackSearch}
                      onChange={(e) => setTrackSearch(e.target.value)}
                    />
                  </div>
                  <div className="field-inline">
                    <label>From (Date)</label>
                    <input type="date" value={trackFrom} onChange={(e) => setTrackFrom(e.target.value)} />
                  </div>
                  <div className="field-inline">
                    <label>To (Date)</label>
                    <input type="date" value={trackTo} onChange={(e) => setTrackTo(e.target.value)} />
                  </div>
                  <div className="field-inline">
                    <label>Sort Order</label>
                    <select value={trackSort} onChange={(e) => setTrackSort(e.target.value as SortOrder)}>
                      <option value="desc">Latest to Oldest</option>
                      <option value="asc">Oldest to Latest</option>
                    </select>
                  </div>
                  {(trackFrom || trackTo || trackSearch) && (
                    <button className="btn sm" onClick={() => { setTrackFrom(''); setTrackTo(''); setTrackSearch(''); }}>Clear</button>
                  )}
                </div>
                <span className="label">{filteredApplications.length} application(s)</span>
              </div>

              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Company</th>
                      <th>Role</th>
                      <th>Source</th>
                      <th>Date &amp; Time</th>
                      <th>Email Status</th>
                      <th>Application Status</th>
                      <th>Interview / Notes</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredApplications.length === 0 ? (
                      <tr><td colSpan={7} style={{ textAlign: 'center', color: '#64748b' }}>No tracked applications in selected range.</td></tr>
                    ) : (
                      filteredApplications.map((a) => (
                        <tr key={a.job_id}>
                          <td><strong>{a.company}</strong></td>
                          <td>{a.job_title}</td>
                          <td>{a.job_source || '-'}</td>
                          <td>{formatFetchedTime(a.application_date)}</td>
                          <td><span className={`badge ${badgeToneClass(a.email_status)}`}>{a.email_status || '-'}</span></td>
                          <td><span className={`badge ${badgeToneClass(a.application_status)}`}>{a.application_status || '-'}</span></td>
                          <td>{a.interview_status || a.notes || '-'}</td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </>
          )}

          {page === 'automation' && (
            <>
              <div className="page-header">
                <div>
                  <h2>Automation Control Center</h2>
                  <p className="subtitle">Manage scheduled discovery workflows and inspect timestamped run logs.</p>
                </div>
              </div>

              <div className="card" style={{ marginBottom: '1rem' }}>
                <p style={{ marginTop: 0 }}>
                  <label style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', cursor: 'pointer' }}>
                    <input type="checkbox" style={{ width: 'auto', margin: 0 }} checked={auto1Enabled} onChange={(e) => setAuto1Enabled(e.target.checked)} />
                    Automation 1: LinkedIn Intake Enabled
                  </label>
                </p>
                <p>
                  <label style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', cursor: 'pointer' }}>
                    <input type="checkbox" style={{ width: 'auto', margin: 0 }} checked={auto2Enabled} onChange={(e) => setAuto2Enabled(e.target.checked)} />
                    Automation 2: Multi-Source Discovery (Every 4 Hours)
                  </label>
                </p>
                <div className="actions-row">
                  <button className="btn primary" onClick={() => runDiscovery(false)}>Run Live Discovery (APIs + Gmail Alerts)</button>
                  <button className="btn" onClick={() => runDiscovery(true)}>Run Sample Test Feed</button>
                  <button className="btn" onClick={checkGmailStatus}>Check Gmail OAuth</button>
                </div>
                {snovUsage && (
                  <p className="label" style={{ marginTop: '0.6rem', marginBottom: 0 }}>
                    <strong>Snov.io Free Quota:</strong> Daily {snovUsage.daily_used}/{snovUsage.daily_cap} · Monthly {snovUsage.monthly_used}/{snovUsage.monthly_limit} ({snovUsage.configured ? 'Connected' : 'Unconfigured'})
                    <br />
                    <span style={{ fontSize: '0.78rem', color: '#64748b' }}>
                      Note: Snov.io is only called when a job has a direct company domain (non-portal URL) and scores ≥ 8.0, or when you run a manual <em>Find HR Contact</em> lookup with a company domain.
                    </span>
                  </p>
                )}
              </div>

              <div className="card" style={{ marginBottom: '1rem' }}>
                <div className="section-title">
                  <span>JobPilot Quiz Bot (@jobpilot_quiz_bot)</span>
                </div>
                <p className="label" style={{ marginTop: 0, marginBottom: '0.6rem', color: '#64748b' }}>
                  Automatic schedule uses the <strong>Automatic Quiz List</strong> at 10:30 AM, 1:30 PM &amp; 4:30 PM IST (3 MCQs/batch). Web trigger uses the <strong>Custom Quiz List</strong> (or any topic you type below).
                </p>
                <div className="actions-row" style={{ flexWrap: 'wrap', marginBottom: '1rem' }}>
                  <input
                    list="quiz-topic-suggestions"
                    style={{ width: '240px', margin: 0 }}
                    placeholder="Topic/Domain (blank = Custom List)"
                    value={quizTopic}
                    onChange={(e) => setQuizTopic(e.target.value)}
                  />
                  <datalist id="quiz-topic-suggestions">
                    {Array.from(
                      new Set([
                        ...customQuizTopics.map((t) => t.topic),
                        ...autoQuizTopics.map((t) => t.topic),
                        ...(profileForm.skills
                          ? profileForm.skills.split(',').map((s) => s.trim()).filter(Boolean)
                          : []),
                      ])
                    ).map((skill) => (
                      <option key={skill} value={skill} />
                    ))}
                  </datalist>
                  <button className="btn primary" onClick={() => sendQuizNow()} disabled={quizSending}>
                    {quizSending ? 'Sending Quiz...' : '🎯 Send Quiz to Telegram (3 MCQs)'}
                  </button>
                  {quizTopic && (
                    <button className="btn" onClick={() => setQuizTopic('')} disabled={quizSending}>
                      Clear Topic
                    </button>
                  )}
                </div>

                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))', gap: '1rem' }}>
                  {/* Table 1: Custom Quiz List (used on Web) */}
                  <div>
                    <div className="section-title" style={{ marginBottom: '0.5rem' }}>
                      <span>Custom Quiz List — Web ({customQuizTopics.length})</span>
                    </div>
                    <div className="actions-row" style={{ marginBottom: '0.5rem' }}>
                      <input
                        style={{ flex: 1, margin: 0 }}
                        placeholder="Add custom topic (e.g. System Design)"
                        value={newCustomQuizTopic}
                        onChange={(e) => setNewCustomQuizTopic(e.target.value)}
                        onKeyDown={(e) => e.key === 'Enter' && addQuizTopic('custom')}
                      />
                      <button className="btn sm primary" onClick={() => addQuizTopic('custom')}>Add</button>
                    </div>
                    <div className="table-wrap">
                      <table>
                        <thead><tr><th>Topic / Domain</th><th>Actions</th></tr></thead>
                        <tbody>
                          {customQuizTopics.length === 0 ? (
                            <tr><td colSpan={2} style={{ textAlign: 'center', color: '#64748b' }}>No custom topics yet — add one above.</td></tr>
                          ) : customQuizTopics.map((item) => {
                            const isEditing = editingQuizTopic?.listType === 'custom' && editingQuizTopic?.id === item.id;
                            return (
                              <tr key={item.id}>
                                <td>
                                  {isEditing ? (
                                    <input
                                      style={{ width: '100%', margin: 0 }}
                                      value={editingQuizTopic.topic}
                                      onChange={(e) => setEditingQuizTopic({ ...editingQuizTopic, topic: e.target.value })}
                                      onKeyDown={(e) => e.key === 'Enter' && saveEditedQuizTopic()}
                                    />
                                  ) : item.topic}
                                </td>
                                <td style={{ whiteSpace: 'nowrap' }}>
                                  {isEditing ? (
                                    <>
                                      <button className="btn sm primary" onClick={saveEditedQuizTopic}>Save</button>{' '}
                                      <button className="btn sm" onClick={() => setEditingQuizTopic(null)}>Cancel</button>
                                    </>
                                  ) : (
                                    <>
                                      <button className="btn sm primary" onClick={() => sendQuizNow(item.topic)} disabled={quizSending}>Send</button>{' '}
                                      <button className="btn sm" onClick={() => setEditingQuizTopic({ listType: 'custom', id: item.id, topic: item.topic })}>Edit</button>{' '}
                                      <button className="btn sm danger" onClick={() => removeQuizTopic('custom', item.id)}>Delete</button>
                                    </>
                                  )}
                                </td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                  </div>

                  {/* Table 2: Automatic Quiz List (10:30, 1:30, 4:30 IST) */}
                  <div>
                    <div className="section-title" style={{ marginBottom: '0.5rem' }}>
                      <span>Automatic Quiz List — 10:30 / 1:30 / 4:30 IST ({autoQuizTopics.length})</span>
                    </div>
                    <div className="actions-row" style={{ marginBottom: '0.5rem' }}>
                      <input
                        style={{ flex: 1, margin: 0 }}
                        placeholder="Add auto topic (e.g. Docker)"
                        value={newAutoQuizTopic}
                        onChange={(e) => setNewAutoQuizTopic(e.target.value)}
                        onKeyDown={(e) => e.key === 'Enter' && addQuizTopic('automatic')}
                      />
                      <button className="btn sm primary" onClick={() => addQuizTopic('automatic')}>Add</button>
                    </div>
                    <div className="table-wrap">
                      <table>
                        <thead><tr><th>Topic / Domain</th><th>Actions</th></tr></thead>
                        <tbody>
                          {autoQuizTopics.length === 0 ? (
                            <tr><td colSpan={2} style={{ textAlign: 'center', color: '#64748b' }}>No automatic topics configured.</td></tr>
                          ) : autoQuizTopics.map((item) => {
                            const isEditing = editingQuizTopic?.listType === 'automatic' && editingQuizTopic?.id === item.id;
                            return (
                              <tr key={item.id}>
                                <td>
                                  {isEditing ? (
                                    <input
                                      style={{ width: '100%', margin: 0 }}
                                      value={editingQuizTopic.topic}
                                      onChange={(e) => setEditingQuizTopic({ ...editingQuizTopic, topic: e.target.value })}
                                      onKeyDown={(e) => e.key === 'Enter' && saveEditedQuizTopic()}
                                    />
                                  ) : item.topic}
                                </td>
                                <td style={{ whiteSpace: 'nowrap' }}>
                                  {isEditing ? (
                                    <>
                                      <button className="btn sm primary" onClick={saveEditedQuizTopic}>Save</button>{' '}
                                      <button className="btn sm" onClick={() => setEditingQuizTopic(null)}>Cancel</button>
                                    </>
                                  ) : (
                                    <>
                                      <button className="btn sm" onClick={() => setEditingQuizTopic({ listType: 'automatic', id: item.id, topic: item.topic })}>Edit</button>{' '}
                                      <button className="btn sm danger" onClick={() => removeQuizTopic('automatic', item.id)}>Delete</button>
                                    </>
                                  )}
                                </td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                  </div>
                </div>
              </div>

              <div className="card">
                <div className="section-title">
                  <span>Direct Employer ATS Watchlist ({watchlist.length})</span>
                </div>
                <div className="actions-row" style={{ flexWrap: 'wrap', marginBottom: '0.75rem' }}>
                  <input style={{ width: '160px', margin: 0 }} placeholder="Company (e.g. Zoho)" value={newWatchCompany} onChange={(e) => setNewWatchCompany(e.target.value)} />
                  <select style={{ width: '150px', margin: 0 }} value={newWatchAts} onChange={(e) => setNewWatchAts(e.target.value)}>
                    <option value="greenhouse">Greenhouse</option>
                    <option value="lever">Lever</option>
                    <option value="ashby">Ashby</option>
                    <option value="smartrecruiters">SmartRecruiters</option>
                    <option value="workable">Workable</option>
                  </select>
                  <input style={{ width: '150px', margin: 0 }} placeholder="Board slug" value={newWatchSlug} onChange={(e) => setNewWatchSlug(e.target.value)} />
                  <input style={{ width: '160px', margin: 0 }} placeholder="Domain (optional)" value={newWatchDomain} onChange={(e) => setNewWatchDomain(e.target.value)} />
                  <button className="btn primary" onClick={addWatchlist}>Add Company</button>
                </div>
                <div className="table-wrap">
                  <table>
                    <thead><tr><th>Company</th><th>ATS</th><th>Slug</th><th>Domain</th><th>Action</th></tr></thead>
                    <tbody>
                      {watchlist.map((w) => (
                        <tr key={w.id}>
                          <td>{w.company_name}</td>
                          <td>{w.ats_type}</td>
                          <td>{w.board_slug}</td>
                          <td>{w.company_domain || '-'}</td>
                          <td><button className="btn sm danger" onClick={() => removeWatchlist(w.id)}>Remove</button></td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>

              <div className="toolbar">
                <div className="filter-group">
                  <div className="field-inline">
                    <label>From (Date &amp; Time)</label>
                    <input type="datetime-local" value={autoFrom} onChange={(e) => setAutoFrom(e.target.value)} />
                  </div>
                  <div className="field-inline">
                    <label>To (Date &amp; Time)</label>
                    <input type="datetime-local" value={autoTo} onChange={(e) => setAutoTo(e.target.value)} />
                  </div>
                  <div className="field-inline">
                    <label>Sort Order</label>
                    <select value={autoSort} onChange={(e) => setAutoSort(e.target.value as SortOrder)}>
                      <option value="desc">Latest to Oldest</option>
                      <option value="asc">Oldest to Latest</option>
                    </select>
                  </div>
                  {(autoFrom || autoTo) && (
                    <button className="btn sm" onClick={() => { setAutoFrom(''); setAutoTo(''); }}>Clear</button>
                  )}
                </div>
                <span className="label">{filteredLogs.length} run(s)</span>
              </div>

              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Execution ID</th>
                      <th>Workflow</th>
                      <th>Start Date &amp; Time</th>
                      <th>End Date &amp; Time</th>
                      <th>Status</th>
                      <th>Details</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredLogs.length === 0 ? (
                      <tr><td colSpan={6} style={{ textAlign: 'center', color: '#64748b' }}>No automation logs in selected range.</td></tr>
                    ) : (
                      filteredLogs.map((l) => (
                        <tr key={l.execution_id}>
                          <td><code>{l.execution_id}</code></td>
                          <td>{l.workflow_name}</td>
                          <td>{formatFetchedTime(l.start_time)}</td>
                          <td>{formatFetchedTime(l.end_time)}</td>
                          <td><span className={`badge ${badgeToneClass(l.execution_status)}`}>{l.execution_status}</span></td>
                          <td>{l.error_details || 'OK'}</td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </>
          )}

          {page === 'profile' && (
            <>
              <div className="page-header">
                <div>
                  <h2>Profile Settings (Source of Truth)</h2>
                  <p className="subtitle">Edits persist to SQLite and live-reload immediately without restarting the backend.</p>
                </div>
              </div>

              {profile && (
                <div className="card" style={{ marginBottom: '1.1rem' }}>
                  <div className="section-title" style={{ flexWrap: 'wrap', gap: '0.5rem' }}>
                    <span>Current Saved Profile</span>
                    <div className="actions-row">
                      <button
                        type="button"
                        className="btn sm primary"
                        onClick={() => {
                          syncProfileForm(profile);
                          setShowFullProfileForm((prev) => !prev);
                        }}
                      >
                        {showFullProfileForm ? 'Hide Full Editor' : 'Edit Full Profile / New'}
                      </button>
                    </div>
                  </div>
                  <div className="profile-kv-list">
                    {(
                      [
                        ['full_name', 'Full Name', profileForm.full_name],
                        ['email', 'Email', profileForm.email],
                        ['phone', 'Phone', profileForm.phone],
                        ['total_experience_years', 'Experience (Years)', profileForm.total_experience_years],
                        ['notice_period', 'Notice Period', profileForm.notice_period],
                        ['linkedin_url', 'LinkedIn URL', profileForm.linkedin_url],
                        ['portfolio_url', 'Portfolio URL', profileForm.portfolio_url],
                        ['github_url', 'GitHub URL', profileForm.github_url],
                        ['salary_min_lpa', 'Salary Min (LPA)', profileForm.salary_min_lpa],
                        ['salary_max_lpa', 'Salary Max (LPA)', profileForm.salary_max_lpa],
                        ['target_roles', 'Target Roles', profileForm.target_roles],
                        ['excluded_roles', 'Excluded Roles', profileForm.excluded_roles],
                        ['preferred_locations', 'Preferred Locations', profileForm.preferred_locations],
                        ['skills', 'Skills', profileForm.skills],
                        ['summary', 'Summary', profileForm.summary],
                      ] as [keyof ProfileFormState, string, string][]
                    ).map(([key, label, value]) => (
                      <div key={key} className="profile-kv-row">
                        <div className="profile-kv-label">{label}</div>
                        <div className="profile-kv-value">
                          {editingProfileField === key ? (
                            <div className="profile-inline-editor">
                              {key === 'summary' ? (
                                <textarea
                                  rows={3}
                                  value={inlineProfileVal}
                                  onChange={(e) => setInlineProfileVal(e.target.value)}
                                />
                              ) : (
                                <input
                                  value={inlineProfileVal}
                                  onChange={(e) => setInlineProfileVal(e.target.value)}
                                />
                              )}
                              <div className="actions-row">
                                <button
                                  type="button"
                                  className="btn sm primary"
                                  disabled={savingProfile}
                                  onClick={() => saveInlineProfileField(key)}
                                >
                                  Save
                                </button>
                                <button
                                  type="button"
                                  className="btn sm"
                                  onClick={() => setEditingProfileField(null)}
                                >
                                  Cancel
                                </button>
                              </div>
                            </div>
                          ) : (
                            <span>{value || <em style={{ color: '#94a3b8' }}>Not set</em>}</span>
                          )}
                        </div>
                        {editingProfileField !== key && (
                          <button
                            type="button"
                            className="btn sm"
                            onClick={() => {
                              setEditingProfileField(key);
                              setInlineProfileVal(value || '');
                            }}
                          >
                            Edit
                          </button>
                        )}
                      </div>
                    ))}
                  </div>
                </div>
              )}

              <div className="card" style={{ marginBottom: '1.1rem' }}>
                <h4 style={{ marginTop: 0 }}>Upload Resume PDF</h4>
                <p className="label" style={{ marginTop: 0 }}>
                  Current Resume Path: <code>{profile?.resume_pdf_path || 'resumes/Dinesh_Palani_Resume.pdf'}</code>
                </p>
                <div className="actions-row">
                  <input
                    ref={resumeInputRef}
                    type="file"
                    accept=".pdf,application/pdf"
                    style={{ width: 'auto', margin: 0 }}
                    onChange={(e) => setResumeFile(e.target.files?.[0] || null)}
                  />
                  <button className="btn primary" disabled={uploadingResume} onClick={uploadResumePdf}>
                    {uploadingResume ? 'Uploading...' : 'Upload Resume PDF'}
                  </button>
                </div>
              </div>

              {(showFullProfileForm || !profile) && (
              <form className="card" onSubmit={saveProfile}>
                <div className="section-title" style={{ flexWrap: 'wrap', gap: '0.5rem' }}>
                  <span>Edit Complete Profile</span>
                  <button
                    type="button"
                    className="btn sm"
                    onClick={() =>
                      setProfileForm({
                        full_name: '',
                        email: '',
                        phone: '',
                        total_experience_years: '',
                        notice_period: '',
                        linkedin_url: '',
                        portfolio_url: '',
                        github_url: '',
                        target_roles: '',
                        excluded_roles: '',
                        preferred_locations: '',
                        salary_min_lpa: '',
                        salary_max_lpa: '',
                        skills: '',
                        summary: '',
                      })
                    }
                  >
                    Clear &amp; Start Fresh
                  </button>
                </div>
                <div className="form-grid">
                  <div>
                    <label className="label">Full Name</label>
                    <input value={profileForm.full_name} onChange={(e) => setProfileForm({ ...profileForm, full_name: e.target.value })} />
                  </div>
                  <div>
                    <label className="label">Email</label>
                    <input value={profileForm.email} onChange={(e) => setProfileForm({ ...profileForm, email: e.target.value })} />
                  </div>
                  <div>
                    <label className="label">Phone</label>
                    <input value={profileForm.phone} onChange={(e) => setProfileForm({ ...profileForm, phone: e.target.value })} />
                  </div>
                  <div>
                    <label className="label">Experience (Years)</label>
                    <input
                      type="number"
                      step="0.5"
                      value={profileForm.total_experience_years}
                      onChange={(e) => setProfileForm({ ...profileForm, total_experience_years: e.target.value })}
                    />
                  </div>
                  <div>
                    <label className="label">Notice Period</label>
                    <input value={profileForm.notice_period} onChange={(e) => setProfileForm({ ...profileForm, notice_period: e.target.value })} />
                  </div>
                  <div>
                    <label className="label">LinkedIn URL</label>
                    <input value={profileForm.linkedin_url} onChange={(e) => setProfileForm({ ...profileForm, linkedin_url: e.target.value })} />
                  </div>
                  <div>
                    <label className="label">Portfolio URL</label>
                    <input value={profileForm.portfolio_url} onChange={(e) => setProfileForm({ ...profileForm, portfolio_url: e.target.value })} />
                  </div>
                  <div>
                    <label className="label">GitHub URL</label>
                    <input value={profileForm.github_url} onChange={(e) => setProfileForm({ ...profileForm, github_url: e.target.value })} />
                  </div>
                  <div>
                    <label className="label">Salary Min (LPA)</label>
                    <input
                      type="number"
                      step="0.5"
                      value={profileForm.salary_min_lpa}
                      onChange={(e) => setProfileForm({ ...profileForm, salary_min_lpa: e.target.value })}
                    />
                  </div>
                  <div>
                    <label className="label">Salary Max (LPA)</label>
                    <input
                      type="number"
                      step="0.5"
                      value={profileForm.salary_max_lpa}
                      onChange={(e) => setProfileForm({ ...profileForm, salary_max_lpa: e.target.value })}
                    />
                  </div>
                  <div className="full-span">
                    <label className="label">Target Roles (comma-separated)</label>
                    <input value={profileForm.target_roles} onChange={(e) => setProfileForm({ ...profileForm, target_roles: e.target.value })} />
                  </div>
                  <div className="full-span">
                    <label className="label">Excluded Roles (comma-separated)</label>
                    <input value={profileForm.excluded_roles} onChange={(e) => setProfileForm({ ...profileForm, excluded_roles: e.target.value })} />
                  </div>
                  <div className="full-span">
                    <label className="label">Preferred Locations (comma-separated)</label>
                    <input
                      value={profileForm.preferred_locations}
                      onChange={(e) => setProfileForm({ ...profileForm, preferred_locations: e.target.value })}
                    />
                  </div>
                  <div className="full-span">
                    <label className="label">Skills (comma-separated)</label>
                    <input value={profileForm.skills} onChange={(e) => setProfileForm({ ...profileForm, skills: e.target.value })} />
                  </div>
                  <div className="full-span">
                    <label className="label">Summary</label>
                    <textarea rows={3} value={profileForm.summary} onChange={(e) => setProfileForm({ ...profileForm, summary: e.target.value })} />
                  </div>
                </div>
                <button type="submit" className="btn primary" disabled={savingProfile}>
                  {savingProfile ? 'Saving...' : 'Save Profile'}
                </button>
              </form>
              )}
            </>
          )}
        </main>
      </div>
    </>
  );
}
