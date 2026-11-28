<!--
  Located stations as dots and interconnectors as linear cable features,
  coloured by fuel group on an OpenInfraMap-styled power infrastructure basemap
  (transmission lines, cables, substations, plants). Hover shows the station;
  click calls `onselect`. Selected features get an ink outline.
-->
<script lang="ts">
	import 'maplibre-gl/dist/maplibre-gl.css';
	// MapLibre runs its tile parsing in a web worker. Point it at the worker as
	// a Vite-built asset (the dep pre-bundler otherwise breaks the worker URL).
	import { setWorkerUrl } from 'maplibre-gl';
	import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url';
	import {
		CircleLayer,
		FillLayer,
		GeoJSONSource,
		LineLayer,
		MapLibre,
		NavigationControl,
		Popup,
		SymbolLayer,
		VectorTileSource
	} from 'svelte-maplibre-gl';
	import { onMount } from 'svelte';
	import type { FeatureCollection, Point } from 'geojson';
	import type { Station } from '#lib/api.js';
	import {
		INTERCONNECTOR_CODES,
		OIM_ATTRIBUTION,
		OIM_FONT,
		POWER_PMTILES_PATH,
		POWER_PMTILES_URL,
		VOLTAGE_LEGEND,
		interconnectorCasingColor,
		interconnectorCasingOpacity,
		interconnectorCasingWidth,
		interconnectorFilter,
		interconnectorHitWidth,
		interconnectorLineWidth,
		labelPaint,
		lineLabelFilter,
		lineLabelLowZoomFilter,
		lineLabelLowZoomText,
		lineLabelText,
		overheadLineFilter,
		plantLabelFilter,
		plantLabelText,
		powerOpacity,
		registerPmtilesProtocol,
		substationLabelFilter,
		substationLabelText,
		substationPointFilter,
		substationRadius,
		substationVisibleFilter,
		undergroundLineFilter,
		voltageColor,
		voltageLineWidth,
		voltageOffset
	} from '#lib/maps/openinframap.js';
	import { currentMode } from '#lib/mode.svelte.js';
	import { CHROME, FUEL_GROUPS, fuelGroup, fuelLabel } from '#lib/palette.js';

	interface Props {
		stations: Station[];
		selected?: string[];
		onselect?: (station: string) => void;
		class?: string;
	}

	let { stations, selected = [], onselect, class: cls = '' }: Props = $props();

	setWorkerUrl(workerUrl);
	registerPmtilesProtocol();

	const mode = $derived(currentMode());
	const style = $derived(
		mode === 'dark'
			? 'https://basemaps.cartocdn.com/gl/dark-matter-gl-style/style.json'
			: 'https://basemaps.cartocdn.com/gl/positron-gl-style/style.json'
	);

	let tilesAvailable = $state(false);
	let showGrid = $state(true);
	const gridVisibility = $derived<'visible' | 'none'>(showGrid ? 'visible' : 'none');

	onMount(() => {
		const ac = new AbortController();
		fetch(POWER_PMTILES_PATH, { method: 'HEAD', signal: ac.signal })
			.then((r) => {
				if (r.ok) tilesAvailable = true;
			})
			.catch(() => {
				// Tiles not generated yet; map still works cleanly with just the basemap + stations.
			});
		return () => ac.abort();
	});

	// Interconnectors are rendered as selectable linear cable features rather than points.
	const interconnectorByCode = $derived(
		new Map(stations.filter((s) => INTERCONNECTOR_CODES.has(s.station)).map((s) => [s.station, s]))
	);
	const visibleInterconnectors = $derived([...interconnectorByCode.keys()]);
	const icFilter = $derived(interconnectorFilter(visibleInterconnectors));
	const icVisibility = $derived<'visible' | 'none'>(
		visibleInterconnectors.length > 0 ? 'visible' : 'none'
	);

	const located = $derived(
		stations.filter(
			(s) => s.latitude !== null && s.longitude !== null && !INTERCONNECTOR_CODES.has(s.station)
		)
	);
	const selectedSet = $derived(new Set(selected));

	const data = $derived<FeatureCollection>({
		type: 'FeatureCollection',
		features: located.map((s) => ({
			type: 'Feature',
			geometry: { type: 'Point', coordinates: [s.longitude!, s.latitude!] },
			properties: {
				station: s.station,
				name: s.name ?? '',
				fuel: s.fuel_type,
				bmus: s.bmus,
				color: fuelGroup(s.fuel_type).color[mode],
				selected: selectedSet.has(s.station)
			}
		}))
	});

	const groupsPresent = $derived(
		FUEL_GROUPS.filter(
			(g) =>
				located.some((s) => fuelGroup(s.fuel_type).id === g.id) ||
				(g.id === 'int' && tilesAvailable && visibleInterconnectors.length > 0)
		)
	);

	const plantFill = $derived(mode === 'dark' ? 'hsl(30, 18%, 45%)' : 'hsl(30, 20%, 35%)');
	const outlineColor = $derived(mode === 'dark' ? 'hsl(220, 10%, 72%)' : 'rgb(30, 30, 30)');
	const subStrokeLow = $derived(mode === 'dark' ? '#1f232a' : '#eee');
	const subStrokeHigh = $derived(mode === 'dark' ? '#d4d8e0' : '#333');
	const textPaint = $derived(labelPaint(mode));
	const interconnectorColor = $derived(fuelGroup('INTFR').color[mode]);

	let hovered = $state<{
		lnglat: [number, number];
		station: string;
		name: string;
		fuel: string;
		bmus: number;
		isLine?: boolean;
	} | null>(null);

	const hoveredIc = $derived(hovered?.isLine ? hovered.station : null);
	const icLineWidth = $derived(interconnectorLineWidth(selected, hoveredIc));
	const icCasingWidth = $derived(interconnectorCasingWidth(selected, hoveredIc));
	const icCasingColor = $derived(interconnectorCasingColor(selected, hoveredIc, mode));
	const icCasingOpacity = $derived(interconnectorCasingOpacity(selected, hoveredIc));
</script>

<div class="relative overflow-hidden rounded-md border bg-card {cls}">
	<MapLibre
		class="size-full"
		{style}
		bounds={[
			[-8.6, 49.8],
			[3.2, 60.9]
		]}
		fitBoundsOptions={{ padding: 8 }}
		minZoom={3}
		maxZoom={16}
		attributionControl={{ compact: true }}
		autoloadGlobalCss={false}
		cursor={hovered ? 'pointer' : ''}
	>
		<NavigationControl position="top-left" showCompass={false} />

		<!-- Self-hosted UK/GB power infrastructure PMTiles overlay (drawn beneath BMU station dots). -->
		{#if tilesAvailable}
			<VectorTileSource
				id="oim-power"
				url={POWER_PMTILES_URL}
				attribution={OIM_ATTRIBUTION}
			>
				<!-- Power plant & solar farm footprints -->
				<FillLayer
					id="oim-power-plant-fill"
					beforeId="stations-dots"
					sourceLayer="power_plant"
					minzoom={5}
					layout={{ visibility: gridVisibility }}
					paint={{
						'fill-color': plantFill,
						'fill-opacity': ['case', ['coalesce', ['get', 'construction'], false], 0.08, 0.22]
					}}
				/>
				<LineLayer
					id="oim-power-plant-outline"
					beforeId="stations-dots"
					sourceLayer="power_plant"
					minzoom={8}
					layout={{ visibility: gridVisibility, 'line-join': 'round' }}
					paint={{
						'line-color': outlineColor,
						'line-opacity': 0.7,
						'line-width': ['interpolate', ['linear'], ['zoom'], 8, 0.5, 16, 2]
					}}
				/>
				<FillLayer
					id="oim-power-solar-area"
					beforeId="stations-dots"
					sourceLayer="power_generator_area"
					filter={['==', ['get', 'source'], 'solar']}
					minzoom={12}
					layout={{ visibility: gridVisibility }}
					paint={{
						'fill-color': '#726BA9',
						'fill-opacity': 0.45,
						'fill-outline-color': outlineColor
					}}
				/>

				<!-- Substation polygons (high zoom) -->
				<FillLayer
					id="oim-power-substation-fill"
					beforeId="stations-dots"
					sourceLayer="power_substation"
					filter={substationVisibleFilter}
					minzoom={12}
					layout={{ visibility: gridVisibility }}
					paint={{
						'fill-color': voltageColor('voltage', mode),
						'fill-opacity': 0.3
					}}
				/>
				<LineLayer
					id="oim-power-substation-outline"
					beforeId="stations-dots"
					sourceLayer="power_substation"
					filter={substationVisibleFilter}
					minzoom={12}
					layout={{ visibility: gridVisibility }}
					paint={{
						'line-color': outlineColor,
						'line-opacity': 0.75,
						'line-width': ['interpolate', ['linear'], ['zoom'], 12, 0.5, 16, 2]
					}}
				/>

				<!-- Underground & subsea cables (interconnectors, offshore export cables) -->
				<LineLayer
					id="oim-power-line-underground-1"
					beforeId="stations-dots"
					sourceLayer="power_line"
					filter={undergroundLineFilter()}
					layout={{ visibility: gridVisibility, 'line-join': 'round', 'line-cap': 'round' }}
					paint={{
						'line-color': voltageColor('voltage', mode),
						'line-width': voltageLineWidth,
						'line-dasharray': [3, 2],
						'line-offset': voltageOffset(1),
						'line-opacity': powerOpacity
					}}
				/>
				<LineLayer
					id="oim-power-line-underground-2"
					beforeId="stations-dots"
					sourceLayer="power_line"
					filter={undergroundLineFilter(['has', 'voltage_2'])}
					minzoom={10}
					layout={{ visibility: gridVisibility, 'line-join': 'round', 'line-cap': 'round' }}
					paint={{
						'line-color': voltageColor('voltage_2', mode),
						'line-width': voltageLineWidth,
						'line-dasharray': [3, 2],
						'line-offset': voltageOffset(2),
						'line-opacity': powerOpacity
					}}
				/>

				<!-- Overhead transmission & distribution lines (multi-circuit) -->
				<LineLayer
					id="oim-power-line-1"
					beforeId="stations-dots"
					sourceLayer="power_line"
					filter={overheadLineFilter()}
					layout={{ visibility: gridVisibility, 'line-join': 'round', 'line-cap': 'round' }}
					paint={{
						'line-color': voltageColor('voltage', mode),
						'line-width': voltageLineWidth,
						'line-offset': voltageOffset(1),
						'line-opacity': powerOpacity
					}}
				/>
				<LineLayer
					id="oim-power-line-2"
					beforeId="stations-dots"
					sourceLayer="power_line"
					filter={overheadLineFilter(['has', 'voltage_2'])}
					minzoom={10}
					layout={{ visibility: gridVisibility, 'line-join': 'round', 'line-cap': 'round' }}
					paint={{
						'line-color': voltageColor('voltage_2', mode),
						'line-width': voltageLineWidth,
						'line-offset': voltageOffset(2),
						'line-opacity': powerOpacity
					}}
				/>
				<LineLayer
					id="oim-power-line-3"
					beforeId="stations-dots"
					sourceLayer="power_line"
					filter={overheadLineFilter(['has', 'voltage_3'])}
					minzoom={10}
					layout={{ visibility: gridVisibility, 'line-join': 'round', 'line-cap': 'round' }}
					paint={{
						'line-color': voltageColor('voltage_3', mode),
						'line-width': voltageLineWidth,
						'line-offset': voltageOffset(3),
						'line-opacity': powerOpacity
					}}
				/>

				<!-- Individual wind turbines (zoomed in) -->
				<CircleLayer
					id="oim-power-wind-turbine"
					beforeId="stations-dots"
					sourceLayer="power_generator"
					filter={['==', ['get', 'source'], 'wind']}
					minzoom={9}
					layout={{ visibility: gridVisibility }}
					paint={{
						'circle-radius': ['interpolate', ['linear'], ['zoom'], 9, 0.7, 14, 2.2],
						'circle-color': mode === 'dark' ? '#e5e7eb' : '#ffffff',
						'circle-stroke-color': mode === 'dark' ? '#111827' : '#334155',
						'circle-stroke-width': ['interpolate', ['linear'], ['zoom'], 9, 0.4, 14, 0.9]
					}}
				/>

				<!-- Substation & converter nodes -->
				<CircleLayer
					id="oim-power-substation-point"
					beforeId="stations-dots"
					sourceLayer="power_substation_point"
					filter={substationPointFilter}
					minzoom={5}
					layout={{ visibility: gridVisibility }}
					paint={{
						'circle-radius': substationRadius,
						'circle-color': voltageColor('voltage', mode),
						'circle-stroke-color': ['interpolate', ['linear'], ['zoom'], 8, subStrokeLow, 12, subStrokeHigh],
						'circle-stroke-width': ['interpolate', ['linear'], ['zoom'], 5, 0, 8, 0.6, 16, 1.8],
						'circle-opacity': powerOpacity,
						'circle-stroke-opacity': powerOpacity
					}}
				/>

				<!-- Selectable interconnector BMUs as linear cable features (stays visible even when background grid is off). -->
				<LineLayer
					id="interconnectors-casing"
					beforeId="stations-dots"
					sourceLayer="power_line"
					filter={icFilter}
					layout={{ visibility: icVisibility, 'line-join': 'round', 'line-cap': 'round' }}
					paint={{
						'line-color': icCasingColor,
						'line-width': icCasingWidth,
						'line-opacity': icCasingOpacity
					}}
				/>
				<LineLayer
					id="interconnectors-line"
					beforeId="stations-dots"
					sourceLayer="power_line"
					filter={icFilter}
					layout={{ visibility: icVisibility, 'line-join': 'round', 'line-cap': 'round' }}
					paint={{
						'line-color': interconnectorColor,
						'line-width': icLineWidth,
						'line-opacity': 0.95
					}}
				/>

				<!-- Infrastructure labels -->
				<SymbolLayer
					id="oim-power-line-label-low"
					beforeId="stations-dots"
					sourceLayer="power_line"
					filter={lineLabelLowZoomFilter}
					minzoom={5}
					maxzoom={10}
					layout={{
						visibility: gridVisibility,
						'text-field': lineLabelLowZoomText,
						'text-font': OIM_FONT,
						'symbol-placement': 'line',
						'symbol-spacing': 450,
						'text-size': ['interpolate', ['linear'], ['zoom'], 5, 8, 10, 10],
						'text-max-angle': 45,
						'text-padding': 16
					}}
					paint={textPaint}
				/>
				<SymbolLayer
					id="oim-power-line-label"
					beforeId="stations-dots"
					sourceLayer="power_line"
					filter={lineLabelFilter}
					minzoom={10}
					layout={{
						visibility: gridVisibility,
						'text-field': lineLabelText,
						'text-font': OIM_FONT,
						'symbol-placement': 'line',
						'symbol-spacing': 400,
						'text-size': ['interpolate', ['linear'], ['zoom'], 10, 10, 16, 13],
						'text-offset': [0, 1],
						'text-max-angle': 20
					}}
					paint={textPaint}
				/>
				<SymbolLayer
					id="oim-power-substation-label"
					beforeId="stations-dots"
					sourceLayer="power_substation_point"
					filter={substationLabelFilter}
					minzoom={9}
					layout={{
						visibility: gridVisibility,
						'text-field': substationLabelText,
						'text-font': OIM_FONT,
						'text-variable-anchor': ['top', 'bottom'],
						'text-radial-offset': 0.8,
						'text-size': ['interpolate', ['linear'], ['zoom'], 9, 9.5, 15, 12],
						'text-max-width': 8
					}}
					paint={textPaint}
				/>
				<SymbolLayer
					id="oim-power-plant-label"
					beforeId="stations-dots"
					sourceLayer="power_plant_point"
					filter={plantLabelFilter}
					minzoom={9}
					layout={{
						visibility: gridVisibility,
						'text-field': plantLabelText,
						'text-font': OIM_FONT,
						'text-variable-anchor': ['top', 'bottom'],
						'text-radial-offset': 0.8,
						'text-size': ['interpolate', ['linear'], ['zoom'], 9, 9.5, 15, 12],
						'text-line-height': 1.1,
						'text-max-width': 10
					}}
					paint={textPaint}
				/>

				<!-- Wide transparent hit-target for hovering and clicking linear interconnectors. -->
				<LineLayer
					id="interconnectors-hit"
					beforeId="stations-dots"
					sourceLayer="power_line"
					filter={icFilter}
					layout={{ visibility: icVisibility, 'line-join': 'round', 'line-cap': 'round' }}
					paint={{
						'line-color': '#000000',
						'line-width': interconnectorHitWidth,
						'line-opacity': 0
					}}
					onmousemove={(e) => {
						if (
							e.target.getLayer('stations-dots') &&
							e.target.queryRenderedFeatures(e.point, { layers: ['stations-dots'] }).length > 0
						) {
							return;
						}
						const code = e.features?.[0]?.properties?.interconnector as string | undefined;
						const st = code ? interconnectorByCode.get(code) : undefined;
						if (!st) return;
						hovered = {
							lnglat: [e.lngLat.lng, e.lngLat.lat],
							station: st.station,
							name: st.name ?? '',
							fuel: st.fuel_type,
							bmus: st.bmus,
							isLine: true
						};
					}}
					onmouseleave={() => {
						if (hovered?.isLine) hovered = null;
					}}
					onclick={(e) => {
						if (
							e.target.getLayer('stations-dots') &&
							e.target.queryRenderedFeatures(e.point, { layers: ['stations-dots'] }).length > 0
						) {
							return;
						}
						const code = e.features?.[0]?.properties?.interconnector as string | undefined;
						if (code && interconnectorByCode.has(code)) onselect?.(code);
					}}
				/>
			</VectorTileSource>
		{/if}

		<!-- Clickable BMU stations layered on top of power infrastructure. -->
		<GeoJSONSource id="stations" {data}>
			<CircleLayer
				id="stations-dots"
				paint={{
					'circle-color': ['get', 'color'],
					'circle-radius': ['interpolate', ['linear'], ['zoom'], 4, 3.8, 8, 7, 13, 8.5],
					'circle-opacity': 0.95,
					'circle-stroke-color': ['case', ['get', 'selected'], CHROME[mode].ink, CHROME[mode].surface],
					'circle-stroke-width': ['case', ['get', 'selected'], 2.5, 1.1]
				}}
				onmousemove={(e) => {
					const f = e.features?.[0];
					if (!f) return;
					const p = f.properties as { station: string; name: string; fuel: string; bmus: number };
					const [lng, lat] = (f.geometry as Point).coordinates;
					hovered = { lnglat: [lng, lat], ...p, isLine: false };
				}}
				onmouseleave={() => {
					if (hovered && !hovered.isLine) hovered = null;
				}}
				onclick={(e) => {
					const s = e.features?.[0]?.properties?.station;
					if (s) onselect?.(s);
				}}
			/>
		</GeoJSONSource>

		{#if hovered}
			<Popup lnglat={hovered.lnglat} closeButton={false} offset={10} class="station-popup">
				<div class="font-display text-sm font-semibold text-foreground">{hovered.station}</div>
				{#if hovered.name}<div class="text-xs text-muted-foreground">{hovered.name}</div>{/if}
				<div class="mt-1 text-xs text-muted-foreground">
					{fuelLabel(hovered.fuel)}, {hovered.bmus} BMU{hovered.bmus === 1 ? '' : 's'}
				</div>
			</Popup>
		{/if}
	</MapLibre>

	{#if tilesAvailable}
		<div class="absolute top-2 right-2 flex flex-col items-end gap-1.5">
			<button
				type="button"
				aria-pressed={showGrid}
				onclick={() => (showGrid = !showGrid)}
				class="rounded-md border bg-card/90 px-2 py-1 text-xs font-medium shadow-sm backdrop-blur-sm transition-colors hover:bg-card {showGrid
					? 'text-foreground'
					: 'text-muted-foreground'}"
			>
				Power grid: {showGrid ? 'on' : 'off'}
			</button>
			{#if showGrid}
				<ul
					class="pointer-events-none grid gap-0.5 rounded-md bg-card/90 px-2 py-1.5 text-xs text-muted-foreground shadow-sm backdrop-blur-sm"
					aria-label="Power grid voltage colours"
				>
					{#each VOLTAGE_LEGEND as tier (tier.label)}
						<li class="flex items-center gap-1.5">
							<span class="h-0.5 w-3.5 rounded-full" style="background:{tier.color[mode]}"></span>{tier.label}
						</li>
					{/each}
					<li class="mt-0.5 flex items-center gap-1.5 border-t border-border/60 pt-0.5">
						<span class="w-3.5 border-t-2 border-dashed border-muted-foreground"></span>Cable
					</li>
				</ul>
			{/if}
		</div>
	{/if}

	<ul
		class="pointer-events-none absolute bottom-2 left-2 grid gap-0.5 rounded-md bg-card/90 px-2 py-1.5 text-xs text-muted-foreground shadow-sm backdrop-blur-sm"
		aria-label="Fuel colours"
	>
		{#each groupsPresent as g (g.id)}
			<li class="flex items-center gap-1.5">
				{#if g.id === 'int'}
					<span class="h-1 w-3.5 rounded-full" style="background:{g.color[mode]}"></span>{g.label}
				{:else}
					<span class="size-2 rounded-full" style="background:{g.color[mode]}"></span>{g.label}
				{/if}
			</li>
		{/each}
	</ul>
</div>

<style>
	:global(.station-popup .maplibregl-popup-content) {
		background: var(--popover);
		color: var(--popover-foreground);
		border: 1px solid var(--border);
		border-radius: 6px;
		padding: 6px 10px;
		box-shadow: 0 4px 16px rgb(0 0 0 / 0.15);
	}
	:global(.station-popup .maplibregl-popup-tip) {
		display: none;
	}
</style>
