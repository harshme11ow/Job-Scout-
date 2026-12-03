(() => {
    const turn = 2 * Math.PI;
    const sampleStep = .059;
    const screen = {radius: 2.83, depth: .52};
    const material = (color, glyphs) => ({color, glyphs});
    const ink = {
        shadow: material('#2c5068', ' .:-'),
        side: material('#52788e', '::--='),
        case: material('#7094a8', ' .:.-'),
        lip: material('#86afc3', '-=+=+'),
        edge: material('#b4dce9', '=++#'),
        screw: material('#e4edf0', '#*+'),
        recess: material('#274e64', ' .::'),
        grip: material('#5e8ba2', 'I|:|'),
        glass: material('#376a82', ' ..: '),
        ring: material('#96c5d5', ':--='),
        axis: material('#84b4c6', ':-='),
        grid: material('#6b9eb2', '.::'),
        scale: material('#8ab9cc', ':+'),
        trail: material('#649eaf', '.:'),
        sweep: material('#b4dce9', '+:#'),
        echo: material('#e4edf0', '*#'),
    };

    function buildRadar() {
        const points = [];

        function dot(x, y, z, paint, bias = 0) {
            const seed = (Math.floor(x * 29) * 73856093 ^ Math.floor(y * 23) * 19349663 ^ Math.floor(z * 23) * 83492791) >>> 0;
            const point = {x, y, z, color: paint.color, glyph: paint.glyphs[seed % paint.glyphs.length], bias, seed};
            points.push(point);
            return point;
        }

        function line(from, to, paint) {
            const delta = to.map((value, index) => value - from[index]);
            const steps = Math.max(1, Math.ceil(Math.hypot(...delta) / .035));
            for (let step = 0; step <= steps; step++) {
                const [x, y, z] = from.map((value, index) => value + delta[index] * step / steps);
                dot(x, y, z, paint, .047);
            }
        }

        const polar = (radius, depth, theta) =>
            [radius * Math.sin(theta), depth, radius * Math.cos(theta)];

        function band(rearRadius, rearDepth, frontRadius, frontDepth, paint) {
            const steps = Math.max(1, Math.ceil(Math.hypot(frontRadius - rearRadius, frontDepth - rearDepth) / sampleStep));
            const sectors = Math.ceil(turn * Math.max(rearRadius, frontRadius) / sampleStep);
            for (let i = 0; i <= steps; i++) {
                const radius = rearRadius + (frontRadius - rearRadius) * i / steps;
                const depth = rearDepth + (frontDepth - rearDepth) * i / steps;
                for (let j = 0; j < sectors; j++) {
                    const theta = j * turn / sectors;
                    const style = typeof paint === 'function' ? paint(theta, i, j) : paint;
                    dot(...polar(radius, depth, theta), style);
                }
            }
        }

        // The round cast housing has cooling grooves and a polished, stepped bezel.
        band(3.30, -.73, 3.51, -.51, ink.shadow);
        band(3.51, -.51, 3.55, -.30, ink.lip);
        band(3.55, -.30, 3.55, .53, (theta, row, sector) => {
            const light = Math.cos(theta + .72);
            if (row === 3 || row === 7 || row === 10) return ink.recess;
            if (sector % 8 < 2) return ink.grip;
            return light > .42 ? ink.case : ink.side;
        });
        band(3.55, .53, 3.52, .67, ink.edge);
        band(3.52, .67, 3.35, .91, (theta) => Math.cos(theta + .64) > .15 ? ink.edge : ink.lip);
        band(3.35, .91, 3.07, .91, ink.side);
        band(3.07, .91, 2.99, .86, ink.edge);
        band(2.99, .86, 2.86, .72, ink.recess);
        band(2.86, .72, screen.radius, .60, ink.lip);

        // Bezel graduations, heavier cardinal marks, and countersunk fasteners.
        for (let i = 0; i < 120; i++) {
            const theta = i * turn / 120;
            const long = i % 10 === 0;
            line(polar(long ? 2.86 : 2.92, .907, theta), polar(3.04, .917, theta),
                long ? ink.edge : ink.scale);
            if (i % 5 === 0) {
                line(polar(3.40, .835, theta), polar(3.47, .786, theta), ink.shadow);
            }
        }
        for (let i = 0; i < 8; i++) {
            const [x, , z] = polar(3.21, .94, (i + .5) * turn / 8);
            for (let segment = 0; segment < 28; segment++) {
                const angle = segment * turn / 28;
                dot(x + .12 * Math.cos(angle), .938, z + .12 * Math.sin(angle), ink.recess, .06);
                dot(x + .084 * Math.cos(angle), .966, z + .084 * Math.sin(angle), ink.screw, .06);
            }
            line([x - .051, .983, z + .034], [x + .051, .983, z - .034], ink.shadow);
        }
        for (const [index, glyph] of [...'NESW'].entries()) {
            dot(...polar(2.64, .638, index * turn / 4), material(ink.edge.color, glyph), .1);
        }

        // The recessed glass carries four range rings, polar grid lines, and echoes.
        const targets = [[-.77, .71], [.81, .9], [1.36, .32], [.57, -1.11], [-1.13, -.66], [-1.83, .33],
            [-.26, -.55], [.39, 1.83], [1.84, -.74], [-1.57, 1.11], [-.35, -1.86]];
        const extent = Math.ceil(screen.radius / sampleStep);
        for (let row = -extent; row <= extent; row++) {
            for (let column = -extent; column <= extent; column++) {
                const x = column * sampleStep;
                const z = row * sampleStep;
                const radius = Math.hypot(x, z);
                if (radius > screen.radius) continue;

                const angle = (Math.atan2(x, z) + turn) % turn;
                const ring = radius > .3 && Math.abs(radius / .63 - Math.round(radius / .63)) < .092;
                const axis = row === 0 || column === 0;
                const spoke = Math.abs(Math.sin(angle * 6)) < .06 && (column + row) % 3 !== 0;
                const scale = radius > 2.54 && Math.abs(Math.sin(angle * 18)) < .22;
                const engraving = scale || ring || axis || spoke;
                const style = scale ? ink.scale : ring ? ink.ring : axis ? ink.axis : spoke ? ink.grid : ink.glass;
                // Preserve thin engraved lines when the projection samples several points into one glyph.
                const point = dot(x, screen.depth, z, style, ring ? .042 : engraving ? .02 : 0);
                const distance = Math.min(...targets.map(([tx, tz]) => Math.hypot(x - tx, (z - tz) * 1.35)));
                point.scope = {angle, engraving, contact: distance < .11 || (distance < .22 && point.seed % 3 === 0)};
            }
        }
        for (let i = 0; i < 32; i++) {
            dot(...polar(.12, .64, i * turn / 32), ink.scale, .075);
        }

        // Engraved bearing window sits within the lower part of the circular bezel.
        for (let z = -3.33; z < -2.97; z += sampleStep) {
            const width = .76 - Math.abs(z + 3.15) * .36;
            for (let x = -width; x <= width; x += sampleStep) {
                dot(x, .944, z, ink.recess, .07);
            }
        }
        line([-.68, .949, -3.33], [.68, .949, -3.33], ink.lip);
        for (const [index, glyph] of [...'BRG '].entries()) {
            dot(0, .966, -3.13, material(ink.scale.color, glyph), .34).columnOffset = index - 3;
        }
        for (let digit = 0; digit < 3; digit++) {
            const point = dot(0, .966, -3.13, ink.echo, .34);
            point.columnOffset = digit + 1;
            point.digit = digit;
        }
        return points;
    }

    function project(points, layout, elapsed, sweep) {
        const {columns, rows, cellWidth, cellHeight, scale, depth, cells} = layout;
        const roll = elapsed / 4200;
        const yaw = .32 + .15 * Math.sin(roll);
        const pitch = .29 + .085 * Math.sin(roll + .55);
        const cy = Math.cos(yaw);
        const sy = Math.sin(yaw);
        const cp = Math.cos(pitch);
        const sp = Math.sin(pitch);
        depth.fill(-Infinity);
        cells.fill(null);

        function plot(point) {
            const y = point.y - .22;
            const forward = point.x * sy + y * cy;
            const column = Math.floor(columns / 2 + (point.x * cy - y * sy) * scale / cellWidth)
                + (point.columnOffset ?? 0);
            const row = Math.floor(rows / 2 + .28 + (forward * sp - point.z * cp) * scale / cellHeight);
            if (column < 0 || column >= columns || row < 0 || row >= rows) return;
            const distance = forward * cp + point.z * sp + point.bias;
            const index = row * columns + column;
            if (distance >= depth[index]) {
                depth[index] = distance;
                cells[index] = point;
            }
        }

        points.forEach(plot);
        const dx = Math.sin(sweep);
        const dz = Math.cos(sweep);
        for (let step = 0; step <= 85; step++) {
            const length = step * screen.radius / 85;
            plot({
                x: dx * length,
                y: screen.depth + .026,
                z: dz * length,
                color: ink.echo.color,
                glyph: step === 85 ? '*' : '+',
                bias: .16,
            });
        }
    }

    function paint(point, sweep, digits) {
        if (!point) return null;
        if (point.digit !== undefined) return {color: ink.echo.color, glyph: digits[point.digit]};
        if (!point.scope) return point;

        const age = (sweep - point.scope.angle + turn) % turn;
        if (point.scope.contact && age < 1.29) {
            return {color: age < .44 ? ink.echo.color : ink.scale.color, glyph: age < .44 ? '*' : '+'};
        }
        if (age < .095 || age > turn - .045) {
            return {color: ink.sweep.color, glyph: point.seed % 3 ? '+' : '#'};
        }
        if (!point.scope.engraving && age < .91 && (point.seed % 11) / 11 < (1 - age / .91) * .78) {
            return {color: ink.trail.color, glyph: age < .32 ? ':' : '.'};
        }
        return point;
    }

    const canvas = document.querySelector('canvas[data-scout-radar]');
    const viewport = canvas?.parentElement;
    const toggle = viewport?.querySelector('.radar-toggle');
    const fallback = viewport?.querySelector('.radar-frame');
    const context = canvas?.getContext('2d');
    if (!context || !fallback || !toggle) return;

    const points = buildRadar();
    const motion = window.matchMedia('(prefers-reduced-motion: reduce)');
    const monospace = getComputedStyle(canvas).getPropertyValue('--mono').trim();
    const icon = toggle.firstElementChild;
    let layout;
    let elapsed = 0;
    let timer = null;
    let paused = false;
    let visible = !('IntersectionObserver' in window);

    function draw() {
        if (!layout) return;
        const {width, height, columns, rows, cellWidth, cellHeight, cells} = layout;
        const sweep = (Math.PI / 4 + elapsed * turn / 8000) % turn;
        project(points, layout, elapsed, sweep);
        const heading = String(Math.floor(sweep * 360 / turn)).padStart(3, '0');
        canvas.dataset.bearing = heading;
        context.clearRect(0, 0, width, height);

        for (let row = 0; row < rows; row++) {
            let column = 0;
            while (column < columns) {
                let point = paint(cells[row * columns + column], sweep, heading);
                if (!point || point.glyph === ' ') {
                    column++;
                    continue;
                }
                const start = column;
                const color = point.color;
                let text = '';
                while (column < columns && point?.color === color) {
                    text += point.glyph;
                    column++;
                    point = paint(cells[row * columns + column], sweep, heading);
                }
                context.fillStyle = color;
                context.fillText(text, (width - columns * cellWidth) / 2 + start * cellWidth, (row + .5) * cellHeight);
            }
        }
    }

    function resize() {
        const width = viewport.clientWidth - 16;
        const height = viewport.clientHeight - 23;
        if (width <= 0 || height <= 0 || (layout?.width === width && layout.height === height)) return;
        const ratio = Math.min(window.devicePixelRatio || 1, 2);
        const fontSize = Math.min(9.6, Math.max(4.7, width / 61));
        canvas.width = Math.round(width * ratio);
        canvas.height = Math.round(height * ratio);
        context.setTransform(ratio, 0, 0, ratio, 0, 0);
        context.font = '500 ' + fontSize + 'px ' + monospace;
        context.textBaseline = 'middle';
        const cellWidth = context.measureText('M').width;
        const cellHeight = fontSize * 1.03;
        const columns = Math.floor(width / cellWidth);
        const rows = Math.floor(height / cellHeight);
        layout = {width, height, cellWidth, cellHeight, columns, rows,
            scale: Math.min(width / 7.95, height / 7.95),
            depth: new Float32Array(columns * rows), cells: new Array(columns * rows)};
        draw();
    }

    function syncPlayback() {
        toggle.hidden = motion.matches;
        if (paused || motion.matches || document.hidden || !visible) {
            clearInterval(timer);
            timer = null;
            return;
        }
        if (timer !== null) return;

        let last = performance.now();
        timer = setInterval(() => {
            const now = performance.now();
            elapsed += Math.min(now - last, 160);
            last = now;
            draw();
        }, 83);
    }

    toggle.addEventListener('click', () => {
        paused = !paused;
        toggle.setAttribute('aria-pressed', String(paused));
        icon.textContent = paused ? '>' : '||';
        syncPlayback();
    });
    motion.addEventListener('change', syncPlayback);
    document.addEventListener('visibilitychange', syncPlayback);
    if ('IntersectionObserver' in window) {
        new IntersectionObserver(([entry]) => {
            visible = entry.intersectionRatio >= .1;
            syncPlayback();
        }, {threshold: .1}).observe(viewport);
    }
    if ('ResizeObserver' in window) {
        new ResizeObserver(resize).observe(viewport);
    } else {
        window.addEventListener('resize', resize);
    }
    canvas.hidden = false;
    fallback.hidden = true;
    resize();
    syncPlayback();
})();
