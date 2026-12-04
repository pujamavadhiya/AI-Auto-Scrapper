import { IResearchAdapter, ModuleMetadata } from './baseAdapter';
import { EnrichmentRecord, ResearchConfig, ResearchProgress } from '../../types';
import { getApiBaseUrl, getAuthHeaders } from '../../config/api';
import { storageService } from '../storageService';

export class DecisionMakerAdapter implements IResearchAdapter {
  readonly metadata: ModuleMetadata = {
    id: 'decision-maker',
    name: 'Decision Maker Finder',
    description: "Searches Google via SerpApi / Serper.dev and LinkedIn Sales Navigator via WizLeads API to find the most senior verified executive and extract Name, Post, and LinkedIn URL.",
    badge: 'SerpApi / Serper / WizLeads',
    category: 'People Intelligence',
    inputRequirements: ['Company Name', 'Website (optional)', 'Company LinkedIn URL (optional)'],
    outputFields: ['Decision Maker Name', 'Decision Maker Post', 'Decision Maker Linkedin', 'Decision Maker Confidence'],
    integrationNote: 'Supports SerpApi, Serper.dev, WizLeads API, or Auto Waterfall across all engines.',
  };

  async enrichSingle(record: EnrichmentRecord, config: ResearchConfig): Promise<EnrichmentRecord> {
    const list = await this.enrichBatch([record], config);
    return list[0] || record;
  }

  async enrichBatch(
    records: EnrichmentRecord[],
    config: ResearchConfig,
    onProgress?: (progress: ResearchProgress) => void,
    signal?: AbortSignal,
    onChunk?: (chunkResults: EnrichmentRecord[]) => void,
    onRecordEnriched?: (record: EnrichmentRecord) => void
  ): Promise<EnrichmentRecord[]> {
    const totalCount = records.length;
    if (totalCount === 0) return [];

    const enrichedList: EnrichmentRecord[] = [];
    const startTime = Date.now();
    const batchSize = 1; // 1 record per batch for fast real-time feedback

    const apiBase = getApiBaseUrl();
    if (!apiBase) {
      throw new Error(
        'Backend server URL is not configured. Please go to Settings to set your Backend API URL (or run locally on http://127.0.0.1:8000).'
      );
    }

    for (let i = 0; i < totalCount; i += batchSize) {
      if (signal?.aborted) {
        throw new DOMException('Operation cancelled', 'AbortError');
      }

      const chunk = records.slice(i, i + batchSize);
      const currentItem = chunk[0];
      const displayName = currentItem.companyName || currentItem.companyWebsite || `Record #${i + 1}`;

      const engine = config.decisionMakerEngine || 'serpapi';
      const engineLabel =
        engine === 'serper'
          ? 'Serper.dev'
          : engine === 'wizleads'
          ? 'WizLeads API'
          : engine === 'waterfall'
          ? 'Waterfall (Serp + WizLeads)'
          : 'SerpApi';

      // Mark row as processing in real time
      const processingChunk = chunk.map((r) => ({
        ...r,
        enrichmentStatus: 'processing' as const,
      }));
      onChunk?.(processingChunk);
      if (onRecordEnriched && processingChunk[0]) {
        onRecordEnriched(processingChunk[0]);
      }

      onProgress?.({
        isActive: true,
        currentIndex: i + 1,
        totalCount,
        percentage: Math.round(((i + 0.3) / totalCount) * 100),
        status: 'running',
        stageMessage: `Querying ${engineLabel} Google LinkedIn registry for "${displayName}"...`,
        currentItemName: displayName,
        leadsFound: enrichedList.filter((r) => r.enrichmentStatus === 'enriched').length,
        leadsProcessed: i,
        elapsedSeconds: Math.floor((Date.now() - startTime) / 1000),
      });

      try {
        const payloadRecords = chunk.map((r) => {
          const compName =
            r.companyName ||
            r.customFields?.['Name'] ||
            r.customFields?.['Company'] ||
            r.customFields?.['Company Name'] ||
            r.customFields?.['company'] ||
            '';

          let siteUrl =
            r.companyWebsite ||
            r.domain ||
            r.customFields?.['Website'] ||
            r.customFields?.['Company URL'] ||
            r.customFields?.['website'] ||
            r.customFields?.['URL'] ||
            r.customFields?.['Domain'] ||
            '';

          let compLi =
            r.companyLinkedinUrl ||
            r.customFields?.['Linkedin'] ||
            r.customFields?.['Company Linkedin'] ||
            r.customFields?.['Company LinkedIn'] ||
            r.customFields?.['companyLinkedin'] ||
            '';

          return {
            ...r,
            companyName: compName,
            companyWebsite: siteUrl,
            companyLinkedinUrl: compLi,
          };
        });

        const activeSettings = storageService.getSettings();
        const effectiveSerperKey = (config.serperApiKey || config.serperKey || activeSettings?.serperApiKey || '').trim();
        const effectiveSerpApiKey = (config.serpApiKey || config.serpapiKey || activeSettings?.serpApiKey || '').trim();
        const effectiveWlKey = (config.wizleadsApiKey || activeSettings?.wizleadsApiKey || '').trim();

        const response = await fetch(`${apiBase}/api/enrich/decision-makers`, {
          method: 'POST',
          headers: getAuthHeaders({
            'Content-Type': 'application/json',
          }),
          body: JSON.stringify({
            records: payloadRecords,
            engine: engine,
            serperKey: effectiveSerperKey || undefined,
            serperApiKey: effectiveSerperKey || undefined,
            serpapiKey: effectiveSerpApiKey || undefined,
            serpApiKey: effectiveSerpApiKey || undefined,
            wizleadsApiKey: effectiveWlKey || undefined,
            wizleadsKey: effectiveWlKey || undefined,
            maxQueries: 2,
            delay: engine === 'serper' ? 0.6 : 0.5,
          }),
          signal,
        });

        if (!response.ok) {
          const errData = await response.json().catch(() => ({}));
          const errMsg = errData.detail || errData.message || `Server error (${response.status})`;
          if (
            response.status === 402 ||
            response.status === 429 ||
            errMsg.toLowerCase().includes('credit') ||
            errMsg.toLowerCase().includes('searches') ||
            errMsg.toLowerCase().includes('quota') ||
            errMsg.toLowerCase().includes('missing or unconfigured') ||
            errMsg.toLowerCase().includes('unauthorized') ||
            errMsg.toLowerCase().includes('invalid api key')
          ) {
            const creditErr: any = new Error(errMsg);
            creditErr.outOfCredits = true;
            creditErr.provider = errData.provider || engine;
            creditErr.partialResults = enrichedList;
            throw creditErr;
          }
          throw new Error(errMsg);
        }

        const data = await response.json();

        // Check if backend returned out of credits status
        if (data.status === 'out_of_credits' || data.outOfCredits) {
          const serverResults: EnrichmentRecord[] = data.results || [];
          const pausedChunk: EnrichmentRecord[] = chunk.map((orig, idx) => {
            const enriched = serverResults[idx];
            return {
              ...orig,
              enrichmentStatus: 'out_of_credits' as const,
              notes: enriched?.notes || `Paused: ${engineLabel} key is out of credits`,
            };
          });
          enrichedList.push(...pausedChunk);
          onChunk?.(pausedChunk);
          if (onRecordEnriched && pausedChunk[0]) {
            onRecordEnriched(pausedChunk[0]);
          }

          const creditErr: any = new Error(data.message || `${engineLabel} key is out of credits`);
          creditErr.outOfCredits = true;
          creditErr.provider = data.provider || engine;
          creditErr.partialResults = enrichedList;
          throw creditErr;
        }

        const serverResults: EnrichmentRecord[] = data.results || [];

        const mergedChunk: EnrichmentRecord[] = chunk.map((orig, idx) => {
          const enriched = serverResults[idx];
          if (!enriched) return orig;

          return {
            ...orig,
            personName: enriched.personName || orig.personName,
            title: enriched.title || orig.title,
            companyWebsite: enriched.companyWebsite || orig.companyWebsite,
            companyLinkedinUrl: enriched.companyLinkedinUrl || orig.companyLinkedinUrl,
            linkedinUrl: enriched.linkedinUrl || orig.linkedinUrl,
            confidenceScore: enriched.confidenceScore ?? orig.confidenceScore,
            enrichmentStatus: enriched.enrichmentStatus || 'enriched',
            notes: enriched.notes || orig.notes,
            lastEnrichedAt: enriched.lastEnrichedAt || new Date().toISOString(),
            customFields: {
              ...(orig.customFields || {}),
              ...(enriched.customFields || {}),
            },
          };
        });

        enrichedList.push(...mergedChunk);
        if (onChunk) {
          onChunk(mergedChunk);
        }
        if (onRecordEnriched && mergedChunk[0]) {
          onRecordEnriched(mergedChunk[0]);
        }

        const foundSoFar = enrichedList.filter((r) => r.enrichmentStatus === 'enriched').length;
        const lastEnriched = mergedChunk[0];

        onProgress?.({
          isActive: true,
          currentIndex: Math.min(i + batchSize, totalCount),
          totalCount,
          percentage: Math.round(((i + batchSize) / totalCount) * 100),
          status: 'running',
          stageMessage: lastEnriched?.personName
            ? `Identified: ${lastEnriched.personName} (${lastEnriched.title}) for "${displayName}"`
            : `Completed analysis for "${displayName}"`,
          currentItemName: displayName,
          leadsFound: foundSoFar,
          leadsProcessed: Math.min(i + batchSize, totalCount),
          elapsedSeconds: Math.floor((Date.now() - startTime) / 1000),
        });
      } catch (err: any) {
        if (err.name === 'AbortError' || err.outOfCredits) {
          throw err;
        }

        console.error('Error enriching decision maker chunk:', err);
        const errorChunk: EnrichmentRecord[] = chunk.map((r) => ({
          ...r,
          enrichmentStatus: 'error',
          notes: `Failed: ${err.message || 'Unknown network error'}`,
        }));

        enrichedList.push(...errorChunk);
        if (onChunk) {
          onChunk(errorChunk);
        }
        if (onRecordEnriched && errorChunk[0]) {
          onRecordEnriched(errorChunk[0]);
        }
      }
    }

    onProgress?.({
      isActive: false,
      currentIndex: totalCount,
      totalCount,
      percentage: 100,
      status: 'completed',
      stageMessage: `Enrichment complete. Found ${enrichedList.filter((r) => r.enrichmentStatus === 'enriched').length} verified decision makers.`,
      currentItemName: '',
      leadsFound: enrichedList.filter((r) => r.enrichmentStatus === 'enriched').length,
      leadsProcessed: totalCount,
      elapsedSeconds: Math.floor((Date.now() - startTime) / 1000),
    });

    return enrichedList;
  }
}

export const decisionMakerService = new DecisionMakerAdapter();
