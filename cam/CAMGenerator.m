%% Sine Cam Generator + DXF Export (roller follower, center bore)
% NOT for the dyno's Scotch yoke: a flat-faced slot needs a plain circle with
% the bore offset by A. This profile in a flat slot binds or rattles.
%
% Makes a cam whose ROLLER follower moves as a pure sine:
%   follower travel = A*sin(n*theta), stroke = 2*A
% dyno.py assumes exactly that motion. Set crank_radius_mm = A in
% dyno_config.json and keep n = 1.
%
% Why the roller matters: drawing r = Rb + A*sin(theta) as the cam surface
% gives sine motion only for a point contact. A roller rides on the surface
% offset by its radius, which distorts the motion (a 10 mm bearing on this
% cam reads peak speed about 3 percent low). Here the ROLLER CENTRE follows
% the sine, and the cam surface is that path moved inward by the roller
% radius.
%
% One roller needs a return spring to keep it on the cam during rebound.
% The spring force must stay above the shock's peak rebound force at the
% top test speed, plus margin, or the roller lifts off and the rebound speed
% is not what dyno.py thinks it is.
clear; clc; close all;

%% ---- USER PARAMETERS ----
Rb = 12;               % Mean cam radius (mm). The surface runs from Rb-A to Rb+A.
A  = 6;                % Amplitude (mm). Stroke = 2*A.
n  = 1;                % Strokes per cam turn. dyno.py assumes 1.
rollerDiameter = [];   % Outer diameter of the bearing that rides on the cam (mm). MUST be set.
Npts = 2000;           % Points on the profile
boreDiameter = 4.013;  % Center bore diameter (mm). NEMA 17 shafts are 5 mm.
filename = 'sine_cam_profile.dxf';

if isempty(rollerDiameter)
    error('Set rollerDiameter to the outer diameter of your follower bearing (mm).');
end
if n ~= 1
    warning('dyno.py assumes one stroke per cam turn (n = 1). Other values give wrong speeds.');
end
Rr = rollerDiameter / 2;
boreRadius = boreDiameter / 2;

%% ---- Get Downloads Folder ----
if ispc
    downloadPath = fullfile(getenv('USERPROFILE'),'Downloads');
else
    downloadPath = fullfile(getenv('HOME'),'Downloads');
end
fullFileName = fullfile(downloadPath, filename);

%% ---- Roller centre path (pitch curve): a pure sine ----
theta = linspace(0, 2*pi, Npts + 1);
theta(end) = [];                       % no repeated point: the closed polyline joins itself
p   = (Rb + Rr) + A*sin(n*theta);      % roller centre distance from the cam axis
dp  = A*n*cos(n*theta);                % dp/dtheta
ddp = -A*n^2*sin(n*theta);             % d2p/dtheta2
px = p .* cos(theta);
py = p .* sin(theta);

%% ---- Cam surface: the pitch curve moved inward by the roller radius ----
tx = dp.*cos(theta) - p.*sin(theta);   % tangent of the pitch curve
ty = dp.*sin(theta) + p.*cos(theta);
tl = hypot(tx, ty);
nx =  ty ./ tl;                        % outward normal
ny = -tx ./ tl;
x = px - Rr*nx;
y = py - Rr*ny;

%% ---- Checks ----
rho = (p.^2 + dp.^2).^1.5 ./ (p.^2 + 2*dp.^2 - p.*ddp);   % pitch curve radius of curvature
convex = rho > 0;
if any(convex & rho <= Rr)
    error('Roller too big for this cam: the surface would undercut. Use a smaller roller or a larger Rb.');
end
r = hypot(x, y);
fprintf('Stroke %.2f mm. Cam surface radius %.2f to %.2f mm.\n', 2*A, min(r), max(r));
fprintf('Max pressure angle %.1f deg (keep under about 30).\n', max(atand(abs(dp ./ p))));
fprintf('Tightest surface curve radius %.2f mm.\n', min(rho(convex)) - Rr);
fprintf('In dyno_config.json set "crank_radius_mm": %g\n', A);
if min(r) - boreRadius < 2
    warning('Less than 2 mm of material between the bore and the cam surface.');
end

%% ---- Plot ----
figure;
plot(x, y, 'b', 'LineWidth', 1.5);
hold on
plot(px, py, 'k--');                                  % roller centre path
tc = linspace(0, 2*pi, 200);
plot(boreRadius*cos(tc), boreRadius*sin(tc), 'r', 'LineWidth', 1.5);
k = round(Npts/4) + 1;                                % roller drawn at theta = 90 deg
plot(px(k) + Rr*cos(tc), py(k) + Rr*sin(tc), 'Color', [0.5 0.5 0.5]);
axis equal;
grid on;
title('Sine cam for a roller follower');
xlabel('X (mm)');
ylabel('Y (mm)');
legend('Cam surface (DXF)', 'Roller centre path', 'Bore', 'Roller');

%% ---- Write DXF File (R12 Format) ----
fid = fopen(fullFileName,'w');
fprintf(fid,'0\nSECTION\n2\nENTITIES\n');

% ---- Cam Polyline (closed) ----
fprintf(fid,'0\nPOLYLINE\n8\n0\n66\n1\n70\n1\n');
for i = 1:length(x)
    fprintf(fid,'0\nVERTEX\n8\n0\n');
    fprintf(fid,'10\n%f\n20\n%f\n30\n0.0\n',x(i),y(i));
end
fprintf(fid,'0\nSEQEND\n');

% ---- Center Bore Circle ----
fprintf(fid,'0\nCIRCLE\n8\n0\n');
fprintf(fid,'10\n0.0\n20\n0.0\n30\n0.0\n');   % Center
fprintf(fid,'40\n%f\n', boreRadius);         % Radius

fprintf(fid,'0\nENDSEC\n0\nEOF\n');
fclose(fid);

disp(['DXF saved to: ', fullFileName]);
