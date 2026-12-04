import React, { useState, useRef, useEffect } from 'react';
import {
  Mail,
  UploadCloud,
  RotateCcw,
  Plus,
  Play,
  CheckCircle2,
  AlertCircle,
  HelpCircle,
  ExternalLink,
  Phone,
  ShieldCheck,
  Search,
  Sparkles,
  Sliders,
  Copy,
  Check,
  FileSpreadsheet,
  Globe,
  Linkedin,
} from 'lucide-react';
import { ModuleHeader } from '../components/common/ModuleHeader';
import { FileUploader } from '../components/common/FileUploader';
import { ColumnMapper } from '../components/common/ColumnMapper';
import { DataTable } from '../components/common/DataTable';
import { ProgressIndicator } from '../components/common/ProgressIndicator';
import { ExportModal } from '../components/common/ExportModal';
import { Button } from '../components/ui/Button';
import { Card, CardHeader, CardTitle, CardDescription, CardContent } from '../components/ui/Card';
import { Badge } from '../components/ui/Badge';
import { EnrichmentRecord, ResearchConfig, ResearchProgress, ColumnMapping } from '../types';
import { ParsedFileResult } from '../services/excelService';
import { contactFinderService } from '../services/adapters';
import { getSampleInitialRecords } from '../services/mockData';
import { getApiBaseUrl, getAuthHeaders } from '../config/api';
import { historyService } from '../services/historyService';
import { storageService } from '../services/storageService';
import { OutOfCreditsBanner } from '../components/common/OutOfCreditsBanner';
import { useAuth } from '../context/AuthContext';

export const ContactFinder: React.FC = () => {
  const { keys: authKeys, updateKeys } = useAuth();
  const [activeTab, setActiveTab] = useState<'table' | 'quick' | 'bulk' | 'upload' | 'config'>('table');
  const [records, setRecords] = useState<EnrichmentRecord[]>([]);
  const [parsedFile, setParsedFile] = useState<ParsedFileResult | null>(null);

  // Active LeadOcean & WizLeads API key state
  const [leadoceanApiKey, setLeadoceanApiKey] = useState<string>(() => {
    return (
      storageService.getSettings()?.leadoceanApiKey ||
      authKeys?.leadocean_api_key ||
      authKeys?.leadoceanApiKey ||
      ''
    );
  });

  const [wizleadsApiKey, setWizleadsApiKey] = useState<string>(() => {
    return (
      storageService.getSettings()?.wizleadsApiKey ||
      authKeys?.wizleads_api_key ||
      authKeys?.wizleadsApiKey ||
      ''
    );
  });

  const [contactProvider, setContactProvider] = useState<'waterfall' | 'wizleads' | 'leadocean'>(() => {
    return storageService.getSettings()?.defaultContactProvider || 'waterfall';
  });

  const [wizleadsStatus, setWizleadsStatus] = useState<{ hasApiKey: boolean; keyPreview: string }>({
    hasApiKey: false,
    keyPreview: 'missing',
  });

  useEffect(() => {
    const loKey = authKeys?.leadocean_api_key || authKeys?.leadoceanApiKey;
    if (loKey) setLeadoceanApiKey(loKey);
    const wlKey = authKeys?.wizleads_api_key || authKeys?.wizleadsApiKey;
    if (wlKey) setWizleadsApiKey(wlKey);
  }, [authKeys?.leadocean_api_key, authKeys?.leadoceanApiKey, authKeys?.wizleads_api_key, authKeys?.wizleadsApiKey]);

  // Out of credits tracking state
  const [outOfCredits, setOutOfCredits] = useState<{
    active: boolean;
    provider?: 'wizleads' | 'leadocean';
    message: string;
    newApiKey: string;
  } | null>(null);

  // Quick single form input state
  const [quickForm, setQuickForm] = useState({
    name: '',
    linkedin: '',
    company: '',
    website: '',
  });

  // Bulk paste text state
  const [bulkPasteText, setBulkPasteText] = useState('');

  // LeadOcean server config state
  const [serverConfig, setServerConfig] = useState<{
    hasApiKey: boolean;
    keyPreview: string;
    url: string;
    authName: string;
    engine: string;
  }>({
    hasApiKey: false,
    keyPreview: 'checking...',
    url: 'https://api.leadocean.io/v1/people/enrich',
    authName: 'x-api-key',
    engine: 'LeadOcean Email & Phone Enricher',
  });

  // Config tab form
  const [configForm, setConfigForm] = useState({
    apiKey: '',
    url: 'https://api.leadocean.io/v1/people/enrich',
    authName: 'x-api-key',
  });
  const [configSaveNotice, setConfigSaveNotice] = useState<string | null>(null);

  // Copied indicator state
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const [config, setConfig] = useState<ResearchConfig>({
    verifyEmails: true,
    findDirectPhones: true,
  });

  const [progress, setProgress] = useState<ResearchProgress>({
    isActive: false,
    currentIndex: 0,
    totalCount: 0,
    percentage: 0,
    status: 'idle',
    stageMessage: '',
    currentItemName: '',
    leadsFound: 0,
    leadsProcessed: 0,
    elapsedSeconds: 0,
  });

  const [exportModalState, setExportModalState] = useState<{
    isOpen: boolean;
    scope: 'all' | 'filtered' | 'selected';
    records: EnrichmentRecord[];
  }>({
    isOpen: false,
    scope: 'all',
    records: [],
  });

  const abortControllerRef = useRef<AbortController | null>(null);

  // Query backend LeadOcean config on mount
  const refreshServerConfig = async () => {
    const apiBase = getApiBaseUrl();
    if (!apiBase) return;
    try {
      const [loRes, wlRes] = await Promise.all([
        fetch(`${apiBase}/api/leadocean/config`, { headers: getAuthHeaders() }),
        fetch(`${apiBase}/api/wizleads/config`, { headers: getAuthHeaders() }),
      ]);
      if (loRes.ok) {
        const data = await loRes.json();
        setServerConfig({
          hasApiKey: !!data.hasApiKey,
          keyPreview: data.keyPreview || 'missing',
          url: data.url || 'https://api.leadocean.io/v1/people/enrich',
          authName: data.authName || 'x-api-key',
          engine: data.engine || 'LeadOcean Email & Phone Enricher',
        });
        setConfigForm({
          apiKey: '',
          url: data.url || 'https://api.leadocean.io/v1/people/enrich',
          authName: data.authName || 'x-api-key',
        });
      }
      if (wlRes.ok) {
        const wdata = await wlRes.json();
        setWizleadsStatus({
          hasApiKey: !!wdata.hasApiKey,
          keyPreview: wdata.keyPreview || 'missing',
        });
      }
    } catch (e) {
      console.warn('Could not query contact finder config:', e);
    }
  };

  useEffect(() => {
    refreshServerConfig();
  }, []);

  const [wizleadsKeyInput, setWizleadsKeyInput] = useState('');

  const handleSaveConfig = async () => {
    const key = configForm.apiKey.trim();
    const wlKey = wizleadsKeyInput.trim();
    const url = configForm.url.trim();
    const authName = configForm.authName.trim();

    if (wlKey) {
      setWizleadsApiKey(wlKey);
      storageService.saveSettings({ wizleadsApiKey: wlKey });
      try {
        await updateKeys({ wizleads_api_key: wlKey, wizleadsApiKey: wlKey });
      } catch (e) {
        console.warn('Failed to update WizLeads auth key:', e);
      }
    }
    if (key) {
      setLeadoceanApiKey(key);
      storageService.saveSettings({ leadoceanApiKey: key });
      try {
        await updateKeys({ leadocean_api_key: key, leadoceanApiKey: key });
      } catch (e) {
        console.warn('Failed to update auth keys:', e);
      }
    }
    if (url) {
      storageService.saveSettings({ leadoceanEndpoint: url });
      try {
        await updateKeys({ leadocean_endpoint: url, leadoceanEndpoint: url });
      } catch (e) {
        console.warn('Failed to update auth endpoint:', e);
      }
    }

    const apiBase = getApiBaseUrl();
    if (!apiBase) return;
    try {
      if (wlKey) {
        await fetch(`${apiBase}/api/wizleads/config`, {
          method: 'POST',
          headers: getAuthHeaders({ 'Content-Type': 'application/json' }),
          body: JSON.stringify({ apiKey: wlKey }),
        });
        setWizleadsKeyInput('');
      }
      if (key || url || authName) {
        await fetch(`${apiBase}/api/leadocean/config`, {
          method: 'POST',
          headers: getAuthHeaders({ 'Content-Type': 'application/json' }),
          body: JSON.stringify({
            apiKey: key || undefined,
            url: url || undefined,
            authName: authName || undefined,
          }),
        });
      }
      setConfigSaveNotice('Provider API settings updated successfully!');
      await refreshServerConfig();
      if (outOfCredits?.active) {
        setOutOfCredits(null);
        setTimeout(() => {
          handleResumeEnrichment(wlKey || key);
        }, 300);
      }
      setTimeout(() => setConfigSaveNotice(null), 3000);
    } catch (e: any) {
      alert(`Failed to save config: ${e.message}`);
    }
  };

  const handleFileParsed = (parsed: ParsedFileResult) => {
    setParsedFile(parsed);
  };

  const handleMappingConfirmed = (newRecords: EnrichmentRecord[], _mapping: ColumnMapping) => {
    const normalized = newRecords.map((r) => {
      // 1. Extract LinkedIn profile URL (most critical for LeadOcean)
      let li = r.linkedinUrl || '';
      if (!li && r.customFields) {
        for (const [k, v] of Object.entries(r.customFields)) {
          const lk = k.toLowerCase();
          const sv = String(v || '').trim();
          if (
            (lk.includes('linkedin') || lk.includes('profile')) &&
            sv.includes('linkedin.com/in/')
          ) {
            li = sv;
            break;
          }
        }
      }
      if (!li && r.customFields) {
        for (const [k, v] of Object.entries(r.customFields)) {
          const sv = String(v || '').trim();
          if (sv.includes('linkedin.com/in/')) {
            li = sv;
            break;
          }
        }
      }
      if (!li) {
        li =
          r.customFields?.['Decision Maker LinkedIn URL'] ||
          r.customFields?.['Decision Maker Linkedin URL'] ||
          r.customFields?.['Decision Maker LinkedIn'] ||
          r.customFields?.['Decision Maker Linkedin'] ||
          r.customFields?.['LinkedIn URL'] ||
          r.customFields?.['Linkedin URL'] ||
          r.customFields?.['LinkedIn Profile'] ||
          r.customFields?.['Profile URL'] ||
          r.customFields?.['linkedin'] ||
          '';
      }

      // Normalize LinkedIn URL format
      const mLi = String(li || '').match(/linkedin\.com\/in\/([^/?#\s]+)/i);
      const cleanLi = mLi ? `https://www.linkedin.com/in/${mLi[1]}` : (li ? String(li).trim() : '');

      // 2. Extract Company Name & Website
      let comp =
        r.companyName ||
        r.customFields?.['Company Name / Domain'] ||
        r.customFields?.['Company / Domain'] ||
        r.customFields?.['Company Name'] ||
        r.customFields?.['Company'] ||
        r.customFields?.['Name'] ||
        '';

      let web =
        r.companyWebsite ||
        r.domain ||
        r.customFields?.['Website'] ||
        r.customFields?.['Domain'] ||
        r.customFields?.['Company URL'] ||
        '';

      // If 'Company Name / Domain' combined header was used:
      if (!web && r.customFields?.['Company Name / Domain']) {
        const rawCompDomain = String(r.customFields['Company Name / Domain']);
        if (rawCompDomain.includes('.') && !rawCompDomain.includes(' ')) {
          web = rawCompDomain;
        } else if (rawCompDomain.includes('/') || rawCompDomain.includes('|')) {
          const parts = rawCompDomain.split(/[/|]/).map((p) => p.trim());
          comp = parts[0] || comp;
          web = parts[1] || web;
        }
      }

      // 3. Extract Decision Maker Name
      const name =
        r.personName ||
        r.customFields?.['Decision Maker Name'] ||
        r.customFields?.['decision maker name'] ||
        r.customFields?.['Contact Name'] ||
        r.customFields?.['Full Name'] ||
        r.customFields?.['Person Name'] ||
        r.customFields?.['name'] ||
        '';

      return {
        ...r,
        companyName: comp,
        companyWebsite: web,
        domain: web ? web.replace(/^https?:\/\/(www\.)?/, '').split('/')[0] : r.domain,
        personName: name,
        linkedinUrl: cleanLi,
        enrichmentStatus: 'idle' as const,
        customFields: {
          ...(r.customFields || {}),
          'Decision Maker Name': name,
          'Decision Maker Linkedin': cleanLi,
          'Decision Maker LinkedIn URL': cleanLi,
          'Company Name': comp,
          Email: r.email || r.customFields?.['Email'] || '',
          Phone: r.phone || r.customFields?.['Phone'] || '',
          'Enrich Status': 'idle',
        },
      };
    });

    setRecords(normalized);
    setParsedFile(null);
    setActiveTab('table');

    storageService.saveProject({
      id: `proj-${Date.now()}`,
      name: `LeadOcean Enrichment (${new Date().toLocaleDateString()})`,
      description: 'Uploaded via LeadOcean Email & Phone Finder',
      moduleType: 'contact-finder',
      records: normalized,
      config,
      status: 'draft',
      createdAt: new Date().toISOString(),
      updatedAt: new Date().toISOString(),
      sourceFileName: parsedFile?.fileName,
      totalRecords: normalized.length,
      enrichedRecords: 0,
    });
  };

  // Add single lead from quick form
  const handleAddQuickLead = async (andEnrich: boolean = true) => {
    if (!quickForm.name && !quickForm.linkedin && !quickForm.company) {
      alert('Please provide at least a Decision Maker Name or LinkedIn URL.');
      return;
    }

    const domain = quickForm.website
      ? quickForm.website.replace(/^https?:\/\/(www\.)?/, '').split('/')[0]
      : '';

    const newRecord: EnrichmentRecord = {
      id: `rec-${Date.now()}-${Math.random().toString(36).substr(2, 6)}`,
      companyName: quickForm.company.trim() || 'Company',
      companyWebsite: quickForm.website.trim(),
      domain,
      personName: quickForm.name.trim(),
      linkedinUrl: quickForm.linkedin.trim(),
      enrichmentStatus: 'idle',
      customFields: {
        'Decision Maker Name': quickForm.name.trim(),
        'Decision Maker Linkedin': quickForm.linkedin.trim(),
        Website: quickForm.website.trim(),
        Company: quickForm.company.trim(),
        Email: '',
        Phone: '',
        'Enrich Status': 'idle',
      },
    };

    setRecords((prev) => [newRecord, ...prev]);
    setQuickForm({ name: '', linkedin: '', company: '', website: '' });
    setActiveTab('table');

    if (andEnrich) {
      // Pass newRecord directly to avoid stale state closure
      handleStartEnrichment([newRecord.id], [newRecord]);
    }
  };

  // Bulk paste parser
  const handleProcessBulkPaste = () => {
    if (!bulkPasteText.trim()) return;

    const lines = bulkPasteText
      .split('\n')
      .map((l) => l.trim())
      .filter((l) => l.length > 0);

    const parsedRecords: EnrichmentRecord[] = lines.map((line, idx) => {
      const parts = line.split(/[,\t|]/).map((p) => p.trim());
      // Try to intelligently detect company vs name vs linkedin vs website
      let comp = parts[0] || '';
      let name = parts[1] || '';
      let li = '';
      let site = '';

      for (const p of parts) {
        if (p.includes('linkedin.com/in/')) {
          li = p;
        } else if (p.startsWith('http://') || p.startsWith('https://') || p.includes('.com') || p.includes('.io') || p.includes('.co')) {
          if (!p.includes('linkedin.com')) site = p;
        }
      }

      if (!li && parts[2]?.includes('linkedin.com')) li = parts[2];
      if (!site && (parts[3] || parts[2])) site = parts[3] || (!parts[2]?.includes('linkedin.com') ? parts[2] : '');

      const domain = site ? site.replace(/^https?:\/\/(www\.)?/, '').split('/')[0] : '';

      return {
        id: `rec-bulk-${Date.now()}-${idx}`,
        companyName: comp || 'Company',
        companyWebsite: site,
        domain,
        personName: name,
        linkedinUrl: li,
        enrichmentStatus: 'idle',
        customFields: {
          'Decision Maker Name': name,
          'Decision Maker Linkedin': li,
          Company: comp,
          Website: site,
          Email: '',
          Phone: '',
          'Enrich Status': 'idle',
        },
      };
    });

    setRecords((prev) => [...parsedRecords, ...prev]);
    setBulkPasteText('');
    setActiveTab('table');
  };

  const handleStartEnrichment = async (
    subsetIds?: string[],
    targetRecords?: EnrichmentRecord[],
    overrideKey?: string,
    overrideProvider?: 'wizleads' | 'leadocean'
  ) => {
    const effectiveKey = (
      (overrideProvider !== 'wizleads' ? overrideKey : '') ||
      leadoceanApiKey ||
      storageService.getSettings()?.leadoceanApiKey ||
      authKeys?.leadocean_api_key ||
      authKeys?.leadoceanApiKey ||
      ''
    ).trim();

    const effectiveWlKey = (
      (overrideProvider === 'wizleads' ? overrideKey : '') ||
      wizleadsApiKey ||
      storageService.getSettings()?.wizleadsApiKey ||
      authKeys?.wizleads_api_key ||
      authKeys?.wizleadsApiKey ||
      ''
    ).trim();

    const hasLo = Boolean(effectiveKey || serverConfig.hasApiKey);
    const hasWl = Boolean(effectiveWlKey || wizleadsStatus.hasApiKey);

    if (contactProvider === 'wizleads' && !hasWl) {
      setOutOfCredits({
        active: true,
        provider: 'wizleads',
        message: 'WizLeads API key is missing. Please enter your WizLeads API key to begin contact enrichment.',
        newApiKey: '',
      });
      return;
    }
    if (contactProvider === 'leadocean' && !hasLo) {
      setOutOfCredits({
        active: true,
        provider: 'leadocean',
        message: 'LeadOcean API key is missing. Please enter your LeadOcean API key to begin contact enrichment.',
        newApiKey: '',
      });
      return;
    }
    if (contactProvider === 'waterfall' && !hasWl && !hasLo) {
      setOutOfCredits({
        active: true,
        provider: 'wizleads',
        message: 'No Contact Enrichment API key configured. Enter your WizLeads API Key (recommended) or LeadOcean API Key below.',
        newApiKey: '',
      });
      return;
    }

    const targets =
      targetRecords && targetRecords.length > 0
        ? targetRecords
        : subsetIds && subsetIds.length > 0
        ? records.filter((r) => subsetIds.includes(r.id))
        : records;

    if (targets.length === 0) return;

    abortControllerRef.current = new AbortController();

    try {
      const activeConfig: ResearchConfig = {
        ...config,
        contactProvider,
        leadoceanApiKey: effectiveKey || undefined,
        wizleadsApiKey: effectiveWlKey || undefined,
        apiKey: effectiveKey || undefined,
      };

      const enrichedBatch = await contactFinderService.enrichBatch(
        targets,
        activeConfig,
        (p) => setProgress(p),
        abortControllerRef.current.signal,
        // onChunk: immediately stream completed chunk into the table
        (chunk) => {
          const map = new Map(chunk.map((item) => [item.id, item]));
          setRecords((prev) =>
            prev.map((r) => map.get(r.id) || r)
          );
        },
        // onRecordEnriched: update row immediately as each record starts processing or finishes
        (record) => {
          setRecords((prev) =>
            prev.map((r) => (r.id === record.id ? record : r))
          );
        }
      );

      // Auto-save into user's private history archive
      const queryTitle =
        parsedFile?.fileName ||
        (targets[0]?.companyName
          ? `${targets[0].companyName}${targets.length > 1 ? ` & ${targets.length - 1} others` : ''}`
          : 'Contact Enrichment');

      historyService.saveSearchHistory({
        moduleType: 'contact-finder',
        searchQuery: queryTitle,
        records: enrichedBatch,
      });
    } catch (err: any) {
      if (err.name === 'AbortError') {
        setProgress((prev) => ({
          ...prev,
          isActive: false,
          status: 'cancelled',
          stageMessage: 'Contact enrichment cancelled.',
        }));
      } else if (err.outOfCredits || err.isIpBlocked) {
        const failProv = (err.provider === 'wizleads' ? 'wizleads' : 'leadocean') as 'wizleads' | 'leadocean';
        setProgress((prev) => ({
          ...prev,
          isActive: false,
          status: 'error',
          stageMessage: err.isIpBlocked ? 'LeadOcean cloud access restricted.' : `Halted: ${failProv === 'wizleads' ? 'WizLeads' : 'LeadOcean'} key invalid or out of credits.`,
        }));
        setOutOfCredits({
          active: true,
          provider: failProv,
          message: err.message || 'Key is invalid, expired, or out of credits. All data fetched so far has been preserved.',
          newApiKey: '',
        });
      } else {
        alert(`Contact enrichment error: ${err.message}`);
      }
    }
  };

  const handleResumeEnrichment = async (overrideApiKey?: string) => {
    const activeProv = outOfCredits?.provider || (contactProvider === 'leadocean' ? 'leadocean' : 'wizleads');
    let newCleanKey = (overrideApiKey || '').trim();

    if (newCleanKey) {
      if (activeProv === 'wizleads') {
        setWizleadsApiKey(newCleanKey);
        storageService.saveSettings({ wizleadsApiKey: newCleanKey });
        try {
          await updateKeys({ wizleads_api_key: newCleanKey, wizleadsApiKey: newCleanKey });
        } catch (e) {
          console.warn('Failed to update WizLeads key:', e);
        }
        const apiBase = getApiBaseUrl();
        if (apiBase) {
          await fetch(`${apiBase}/api/wizleads/config`, {
            method: 'POST',
            headers: getAuthHeaders({ 'Content-Type': 'application/json' }),
            body: JSON.stringify({ apiKey: newCleanKey }),
          }).catch(() => {});
          await refreshServerConfig();
        }
      } else {
        setLeadoceanApiKey(newCleanKey);
        storageService.saveSettings({ leadoceanApiKey: newCleanKey });
        try {
          await updateKeys({ leadocean_api_key: newCleanKey, leadoceanApiKey: newCleanKey });
        } catch (e) {
          console.warn('Failed to update LeadOcean key:', e);
        }
        const apiBase = getApiBaseUrl();
        if (apiBase) {
          await fetch(`${apiBase}/api/leadocean/config`, {
            method: 'POST',
            headers: getAuthHeaders({ 'Content-Type': 'application/json' }),
            body: JSON.stringify({ apiKey: newCleanKey }),
          }).catch(() => {});
          await refreshServerConfig();
        }
      }
    }

    setOutOfCredits(null);

    const remaining = records.filter(
      (r) =>
        r.enrichmentStatus === 'out_of_credits' ||
        (!r.email && !r.phone && r.enrichmentStatus !== 'enriched')
    );

    if (remaining.length === 0) {
      alert('All records have already been enriched!');
      return;
    }

    handleStartEnrichment(
      remaining.map((r) => r.id),
      remaining,
      newCleanKey || undefined,
      activeProv
    );
  };

  const handleCancelEnrichment = () => {
    abortControllerRef.current?.abort();
  };

  const openExportModal = (scope: 'all' | 'filtered' | 'selected', recordsToExport: EnrichmentRecord[]) => {
    setExportModalState({
      isOpen: true,
      scope,
      records: recordsToExport,
    });
  };

  const copyToClipboard = (text: string, id: string) => {
    if (!text) return;
    navigator.clipboard.writeText(text);
    setCopiedId(id);
    setTimeout(() => setCopiedId(null), 1800);
  };

  const pendingCount = records.filter(
    (r) => !r.email && !r.phone && r.enrichmentStatus !== 'enriched'
  ).length;

  return (
    <div className="space-y-6">
      <ModuleHeader
        title={contactFinderService.metadata.name}
        badge={contactFinderService.metadata.badge}
        description={contactFinderService.metadata.description}
        icon={Mail}
        inputRequirements={contactFinderService.metadata.inputRequirements}
        outputFields={contactFinderService.metadata.outputFields}
        integrationNote={contactFinderService.metadata.integrationNote}
        onRunEnrichment={() => handleStartEnrichment()}
        isRunning={progress.isActive}
        totalRecordsCount={records.length}
      />

      {/* WizLeads + LeadOcean Configuration & Engine Status Banner */}
      <div className="p-4 rounded-xl border bg-slate-900 text-white flex flex-col lg:flex-row lg:items-center justify-between gap-3 shadow-md">
        <div className="flex items-start sm:items-center gap-3">
          <div
            className={`w-9 h-9 rounded-lg flex items-center justify-center shrink-0 ${
              serverConfig.hasApiKey || wizleadsStatus.hasApiKey
                ? 'bg-emerald-500/20 text-emerald-400'
                : 'bg-amber-500/20 text-amber-400'
            }`}
          >
            {serverConfig.hasApiKey || wizleadsStatus.hasApiKey ? (
              <CheckCircle2 className="w-5 h-5" />
            ) : (
              <AlertCircle className="w-5 h-5" />
            )}
          </div>
          <div>
            <div className="flex items-center gap-2 flex-wrap">
              <span className="font-bold text-sm text-white">Email & Phone Enrichment Engine</span>
              <span className="text-[10px] font-bold px-2 py-0.5 rounded-full uppercase tracking-wider bg-violet-500/20 text-violet-200 border border-violet-500/30">
                WizLeads: {wizleadsStatus.hasApiKey ? wizleadsStatus.keyPreview : 'Not Set'}
              </span>
              <span className="text-[10px] font-bold px-2 py-0.5 rounded-full uppercase tracking-wider bg-emerald-500/20 text-emerald-300 border border-emerald-500/30">
                LeadOcean: {serverConfig.hasApiKey ? serverConfig.keyPreview : 'Not Set'}
              </span>
            </div>
            <div className="mt-2 flex flex-wrap items-center gap-1.5">
              {(
                [
                  { id: 'waterfall', label: 'Waterfall (WizLeads Email + LeadOcean Phone/Email)' },
                  { id: 'wizleads', label: 'WizLeads Only (Email ID Only)' },
                  { id: 'leadocean', label: 'LeadOcean Only' },
                ] as const
              ).map((opt) => (
                <button
                  key={opt.id}
                  type="button"
                  onClick={() => {
                    setContactProvider(opt.id);
                    storageService.saveSettings({ defaultContactProvider: opt.id });
                  }}
                  className={`px-2.5 py-1 rounded-lg text-[11px] font-semibold transition-all border ${
                    contactProvider === opt.id
                      ? 'bg-violet-600 text-white border-violet-400 shadow-xs'
                      : 'bg-slate-800 text-slate-300 border-slate-700 hover:bg-slate-700'
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          </div>
        </div>

        <div className="flex items-center gap-2">
          {!serverConfig.hasApiKey && !wizleadsStatus.hasApiKey && (
            <button
              type="button"
              onClick={() => setActiveTab('config')}
              className="px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white font-semibold text-xs transition-all shadow-xs"
            >
              Configure API Keys
            </button>
          )}
          <button
            type="button"
            onClick={() => setActiveTab('config')}
            className="px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs font-medium border border-slate-700 transition-all flex items-center gap-1.5"
          >
            <Sliders className="w-3.5 h-3.5" />
            Provider Keys
          </button>
        </div>
      </div>

      {/* Out of Credits Alert Banner */}
      {outOfCredits?.active && (
        <OutOfCreditsBanner
          providerName={outOfCredits.provider === 'wizleads' ? 'WizLeads' : 'LeadOcean'}
          message={outOfCredits.message}
          onSaveAndResume={(newKey) => handleResumeEnrichment(newKey)}
          onResume={() => handleResumeEnrichment()}
          onDismiss={() => setOutOfCredits(null)}
        />
      )}

      {/* Navigation Tabs */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 bg-white p-2 rounded-xl border border-slate-200/80 shadow-xs">
        <div className="flex items-center gap-1.5 flex-wrap">
          <button
            type="button"
            onClick={() => setActiveTab('table')}
            className={`px-3.5 py-1.5 rounded-lg text-xs font-semibold transition-all ${
              activeTab === 'table'
                ? 'bg-blue-50 text-blue-700 shadow-xs'
                : 'text-slate-600 hover:text-slate-900 hover:bg-slate-50'
            }`}
          >
            Leads Table ({records.length})
          </button>

          <button
            type="button"
            onClick={() => setActiveTab('quick')}
            className={`px-3.5 py-1.5 rounded-lg text-xs font-semibold transition-all flex items-center gap-1.5 ${
              activeTab === 'quick'
                ? 'bg-blue-50 text-blue-700 shadow-xs'
                : 'text-slate-600 hover:text-slate-900 hover:bg-slate-50'
            }`}
          >
            <Plus className="w-3.5 h-3.5" />
            Single Lead Lookup
          </button>

          <button
            type="button"
            onClick={() => setActiveTab('bulk')}
            className={`px-3.5 py-1.5 rounded-lg text-xs font-semibold transition-all flex items-center gap-1.5 ${
              activeTab === 'bulk'
                ? 'bg-blue-50 text-blue-700 shadow-xs'
                : 'text-slate-600 hover:text-slate-900 hover:bg-slate-50'
            }`}
          >
            <Sparkles className="w-3.5 h-3.5" />
            Bulk Paste
          </button>

          <button
            type="button"
            onClick={() => setActiveTab('upload')}
            className={`px-3.5 py-1.5 rounded-lg text-xs font-semibold transition-all flex items-center gap-1.5 ${
              activeTab === 'upload'
                ? 'bg-blue-50 text-blue-700 shadow-xs'
                : 'text-slate-600 hover:text-slate-900 hover:bg-slate-50'
            }`}
          >
            <UploadCloud className="w-3.5 h-3.5" />
            Upload File
          </button>

          <button
            type="button"
            onClick={() => setActiveTab('config')}
            className={`px-3.5 py-1.5 rounded-lg text-xs font-semibold transition-all flex items-center gap-1.5 ${
              activeTab === 'config'
                ? 'bg-blue-50 text-blue-700 shadow-xs'
                : 'text-slate-600 hover:text-slate-900 hover:bg-slate-50'
            }`}
          >
            <Sliders className="w-3.5 h-3.5" />
            API Key Settings
          </button>
        </div>

        <div className="flex items-center gap-2">
          {outOfCredits?.active ? (
            <Button
              size="sm"
              onClick={() => handleResumeEnrichment()}
              className="text-xs bg-amber-600 hover:bg-amber-700 text-white font-semibold animate-pulse"
            >
              <Play className="w-3.5 h-3.5 mr-1" />
              Resume Enrichment
            </Button>
          ) : pendingCount > 0 ? (
            <Button
              size="sm"
              onClick={() => handleStartEnrichment()}
              disabled={progress.isActive}
              className="text-xs bg-emerald-600 hover:bg-emerald-700 text-white"
            >
              <Play className="w-3.5 h-3.5 mr-1" />
              Enrich {pendingCount} Pending Leads
            </Button>
          ) : null}

          {records.length > 0 && (
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                setRecords([]);
                setOutOfCredits(null);
                setActiveTab('table');
              }}
              className="text-xs text-slate-500 hover:text-rose-600 hover:bg-rose-50"
            >
              <RotateCcw className="w-3.5 h-3.5 mr-1" />
              Clear Table
            </Button>
          )}
        </div>
      </div>

      <ProgressIndicator
        progress={progress}
        onCancel={handleCancelEnrichment}
        moduleName={contactFinderService.metadata.name}
      />

      {/* TAB 1: Single Lead Quick Lookup */}
      {activeTab === 'quick' && (
        <Card className="border-emerald-200 shadow-xs">
          <CardHeader className="p-5 border-b border-slate-100 bg-emerald-50/40">
            <div className="flex items-center gap-2">
              <Mail className="w-5 h-5 text-emerald-600" />
              <div>
                <CardTitle className="text-base text-slate-900">
                  Direct Decision Maker Email & Phone Lookup
                </CardTitle>
                <CardDescription className="text-xs mt-0.5">
                  Enter a prospect's details to query LeadOcean for verified email address and direct phone.
                </CardDescription>
              </div>
            </div>
          </CardHeader>

          <CardContent className="p-5 space-y-4">
            <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-4 gap-3">
              <div className="space-y-1">
                <label className="text-xs font-semibold text-slate-700">
                  Decision Maker Name *
                </label>
                <input
                  type="text"
                  value={quickForm.name}
                  onChange={(e) => setQuickForm({ ...quickForm, name: e.target.value })}
                  placeholder="e.g. Feruz Khasanov"
                  className="w-full px-3 py-2 text-xs rounded-lg border border-slate-300 focus:outline-hidden focus:ring-2 focus:ring-emerald-500/20 focus:border-emerald-500"
                />
              </div>

              <div className="space-y-1">
                <label className="text-xs font-semibold text-slate-700">
                  Decision Maker LinkedIn URL
                </label>
                <input
                  type="text"
                  value={quickForm.linkedin}
                  onChange={(e) => setQuickForm({ ...quickForm, linkedin: e.target.value })}
                  placeholder="https://www.linkedin.com/in/feruz-khasanov..."
                  className="w-full px-3 py-2 text-xs rounded-lg border border-slate-300 focus:outline-hidden focus:ring-2 focus:ring-emerald-500/20 focus:border-emerald-500"
                />
              </div>

              <div className="space-y-1">
                <label className="text-xs font-semibold text-slate-700">
                  Company Name
                </label>
                <input
                  type="text"
                  value={quickForm.company}
                  onChange={(e) => setQuickForm({ ...quickForm, company: e.target.value })}
                  placeholder="e.g. Sevencore"
                  className="w-full px-3 py-2 text-xs rounded-lg border border-slate-300 focus:outline-hidden focus:ring-2 focus:ring-emerald-500/20 focus:border-emerald-500"
                />
              </div>

              <div className="space-y-1">
                <label className="text-xs font-semibold text-slate-700">
                  Company Website / Domain
                </label>
                <input
                  type="text"
                  value={quickForm.website}
                  onChange={(e) => setQuickForm({ ...quickForm, website: e.target.value })}
                  placeholder="https://sevencore.com"
                  className="w-full px-3 py-2 text-xs rounded-lg border border-slate-300 focus:outline-hidden focus:ring-2 focus:ring-emerald-500/20 focus:border-emerald-500"
                />
              </div>
            </div>

            <div className="flex gap-2 justify-end pt-2">
              <Button
                variant="outline"
                size="sm"
                onClick={() => handleAddQuickLead(false)}
                className="text-xs"
              >
                Add to Table Only
              </Button>
              <Button
                size="sm"
                onClick={() => handleAddQuickLead(true)}
                className="text-xs bg-emerald-600 hover:bg-emerald-700 text-white"
              >
                <Search className="w-3.5 h-3.5 mr-1.5" />
                Find Email & Phone Now
              </Button>
            </div>
          </CardContent>
        </Card>
      )}

      {/* TAB 2: Bulk Paste */}
      {activeTab === 'bulk' && (
        <Card className="border-slate-200 shadow-xs">
          <CardHeader className="p-5 border-b border-slate-100">
            <CardTitle className="text-base text-slate-900">Bulk Paste Decision Makers</CardTitle>
            <CardDescription className="text-xs mt-0.5">
              Paste rows with Company, Name, LinkedIn URL, Website separated by commas, tabs, or pipes.
            </CardDescription>
          </CardHeader>
          <CardContent className="p-5 space-y-4">
            <textarea
              rows={6}
              value={bulkPasteText}
              onChange={(e) => setBulkPasteText(e.target.value)}
              placeholder={`Stripe, Patrick Collison, https://www.linkedin.com/in/patrickcollison, https://stripe.com\nZapier, Wade Foster, https://www.linkedin.com/in/wadefoster, https://zapier.com\nSevencore, Feruz Khasanov, https://www.linkedin.com/in/feruz-khasanov-102aa8397, https://sevencore.com`}
              className="w-full p-3 font-mono text-xs rounded-lg border border-slate-300 focus:outline-hidden focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500"
            />
            <div className="flex justify-between items-center">
              <span className="text-[11px] text-slate-500">
                Format: <code className="bg-slate-100 px-1 py-0.5 rounded">Company, Name, LinkedIn, Website</code>
              </span>
              <Button
                size="sm"
                onClick={handleProcessBulkPaste}
                disabled={!bulkPasteText.trim()}
                className="text-xs bg-blue-600 hover:bg-blue-700 text-white"
              >
                Parse and Add to Table
              </Button>
            </div>
          </CardContent>
        </Card>
      )}

      {/* TAB 3: File Upload */}
      {activeTab === 'upload' && (
        <div className="p-6 rounded-2xl bg-white border border-slate-200/80 shadow-xs space-y-6">
          {!parsedFile ? (
            <div className="max-w-2xl mx-auto space-y-4">
              <div className="text-center space-y-1">
                <h3 className="text-base font-bold text-slate-900">
                  Upload Leads Sheet for LeadOcean Enrichment
                </h3>
                <p className="text-xs text-slate-500">
                  Supports CSV, XLSX with columns: <strong>company name</strong>, <strong>website</strong>,{' '}
                  <strong>decision maker name</strong>, <strong>decision maker linkedin url</strong>.
                </p>
              </div>
              <FileUploader onFileParsed={handleFileParsed} />
            </div>
          ) : (
            <ColumnMapper
              parsedFile={parsedFile}
              onMappingConfirmed={handleMappingConfirmed}
              onCancel={() => setParsedFile(null)}
            />
          )}
        </div>
      )}

      {/* TAB 4: LeadOcean Settings */}
      {activeTab === 'config' && (
        <Card className="border-slate-200 shadow-xs">
          <CardHeader className="p-5 border-b border-slate-100">
            <div className="flex items-center gap-2">
              <Sliders className="w-5 h-5 text-emerald-600" />
              <div>
                <CardTitle className="text-base text-slate-900">LeadOcean Provider Settings</CardTitle>
                <CardDescription className="text-xs mt-0.5">
                  Configure API endpoint, authentication header, and request payload schema.
                </CardDescription>
              </div>
            </div>
          </CardHeader>

          <CardContent className="p-5 space-y-4">
            {configSaveNotice && (
              <div className="p-3 rounded-lg bg-emerald-50 border border-emerald-200 text-xs text-emerald-800 font-semibold flex items-center gap-2">
                <CheckCircle2 className="w-4 h-4 text-emerald-600" />
                {configSaveNotice}
              </div>
            )}

            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div className="space-y-1.5">
                <label className="block text-xs font-semibold text-slate-800">
                  WizLeads API Key (<code className="font-mono text-[10px]">x-api-key</code>)
                </label>
                <input
                  type="password"
                  value={wizleadsKeyInput}
                  onChange={(e) => setWizleadsKeyInput(e.target.value)}
                  placeholder={wizleadsStatus.hasApiKey ? `Current: ${wizleadsStatus.keyPreview}` : 'Enter WizLeads API key (wl_...)'}
                  className="w-full px-3 py-2 text-xs font-mono rounded-lg border border-slate-300 focus:outline-hidden focus:ring-2 focus:ring-violet-500/20"
                />
                <p className="text-[11px] text-slate-500">
                  Finds SMTP-verified work/personal emails only (no phone extraction via WizLeads).
                </p>
              </div>

              <div className="space-y-1.5">
                <label className="block text-xs font-semibold text-slate-800">
                  LeadOcean API Key
                </label>
                <input
                  type="password"
                  value={configForm.apiKey}
                  onChange={(e) => setConfigForm({ ...configForm, apiKey: e.target.value })}
                  placeholder={serverConfig.hasApiKey ? `Current: ${serverConfig.keyPreview}` : 'Enter LeadOcean API key'}
                  className="w-full px-3 py-2 text-xs font-mono rounded-lg border border-slate-300 focus:outline-hidden focus:ring-2 focus:ring-emerald-500/20"
                />
                <p className="text-[11px] text-slate-500">
                  Stored securely in your backend <code className="bg-slate-100 px-1 py-0.5 rounded font-mono">.env</code>.
                </p>
              </div>

              <div className="space-y-1.5">
                <label className="block text-xs font-semibold text-slate-800">
                  API Endpoint URL
                </label>
                <input
                  type="text"
                  value={configForm.url}
                  onChange={(e) => setConfigForm({ ...configForm, url: e.target.value })}
                  placeholder="https://api.leadocean.io/v1/people/enrich"
                  className="w-full px-3 py-2 text-xs font-mono rounded-lg border border-slate-300 focus:outline-hidden focus:ring-2 focus:ring-emerald-500/20"
                />
                <p className="text-[11px] text-slate-500">
                  Default: <code className="bg-slate-100 px-1 py-0.5 rounded font-mono">https://api.leadocean.io/v1/people/enrich</code>
                </p>
              </div>

              <div className="space-y-1.5">
                <label className="block text-xs font-semibold text-slate-800">
                  Authentication Header Name
                </label>
                <input
                  type="text"
                  value={configForm.authName}
                  onChange={(e) => setConfigForm({ ...configForm, authName: e.target.value })}
                  placeholder="x-api-key"
                  className="w-full px-3 py-2 text-xs font-mono rounded-lg border border-slate-300 focus:outline-hidden focus:ring-2 focus:ring-emerald-500/20"
                />
                <p className="text-[11px] text-slate-500">
                  Usually <code className="bg-slate-100 px-1 py-0.5 rounded font-mono">x-api-key</code> or <code className="bg-slate-100 px-1 py-0.5 rounded font-mono">Authorization</code>
                </p>
              </div>
            </div>

            <div className="pt-2 flex justify-end">
              <Button
                size="sm"
                onClick={handleSaveConfig}
                className="text-xs bg-emerald-600 hover:bg-emerald-700 text-white"
              >
                Save LeadOcean Settings
              </Button>
            </div>
          </CardContent>
        </Card>
      )}

      {/* TAB 5: Leads Table View */}
      {activeTab === 'table' && (
        <DataTable
          records={records}
          onRecordsChange={setRecords}
          onRunSelectedEnrichment={(selectedIds) => handleStartEnrichment(selectedIds)}
          onOpenExportModal={openExportModal}
          isLoading={progress.isActive}
        />
      )}

      <ExportModal
        isOpen={exportModalState.isOpen}
        onClose={() => setExportModalState((prev) => ({ ...prev, isOpen: false }))}
        scope={exportModalState.scope}
        records={exportModalState.records}
        allRecordsCount={records.length}
        filteredRecordsCount={exportModalState.records.length}
        selectedRecordsCount={exportModalState.records.length}
        moduleType="contact-finder"
        projectName="LeadOcean_Enriched_Contacts"
      />
    </div>
  );
};
