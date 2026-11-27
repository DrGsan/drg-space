import {tText,locale,languages} from "../../../core/i18n.js";
import {widgetSize} from '../sizes.js';
export const clockDefaults = Object.freeze({
  mode:'analog', timezone:'local', label:'', theme:'classic',
  show_seconds:true, show_timezone:true, show_date:true, hour_format:'24h',
  date_format:'dd.mm.yyyy', date_template:'DD.MM.YYYY',
  cities:[],
});
export function clockModeTitle(mode) {
  if (mode === 'solar') return tText('dashboard:clockSolar');
  return mode === 'digital' ? tText('dashboard:digital') : tText('dashboard:analog');
}
export const clockThemes=mode=>mode==='digital'?['classic','minimal','station','segments','flip','accent']:['classic','minimal','station','roman','orbit','bold'];
export function clockTheme(mode, theme) {
  if (mode === 'solar' && clockThemes('digital').includes(theme)) return theme;
  return clockThemes(mode).includes(theme) ? theme : 'classic';
}
export const clockCapacity=size=>({'1x1':1,'2x1':2,'1x2':2,'2x2':4}[widgetSize(size)]||1);
// Coordinates of the named presets (bundled GeoNames city reference).
// In particular, the Asia/Shanghai option represents Beijing.
const regionPresets = [
  ['local', 'dashboard:deviceTimeZone'],
  ['UTC', null],
  ['Europe/Kaliningrad', 'dashboard:kaliningrad', 54.70639, 20.51102],
  ['Europe/Moscow', 'dashboard:moscow', 55.75204, 37.61781],
  ['Europe/Samara', 'dashboard:samara', 53.20767, 50.13553],
  ['Asia/Yekaterinburg', 'dashboard:yekaterinburg', 56.85733, 60.61529],
  ['Asia/Omsk', 'dashboard:omsk', 54.99244, 73.36859],
  ['Asia/Novosibirsk', 'dashboard:novosibirsk', 55.02259, 82.93175],
  ['Asia/Krasnoyarsk', 'dashboard:krasnoyarsk', 56.03742, 92.93136],
  ['Asia/Irkutsk', 'dashboard:irkutsk', 52.29566, 104.29076],
  ['Asia/Yakutsk', 'dashboard:yakutsk', 62.03114, 129.72288],
  ['Asia/Vladivostok', 'dashboard:vladivostok', 43.10562, 131.87353],
  ['Asia/Magadan', 'dashboard:magadan', 59.56274, 150.80211],
  ['Asia/Kamchatka', 'dashboard:petropavlovskKamchatsky', 53.06393, 158.62751],
  ['Europe/London', 'dashboard:london', 51.50853, -0.12574],
  ['Europe/Paris', 'dashboard:paris', 48.85341, 2.3488],
  ['Europe/Berlin', 'dashboard:berlin', 52.52437, 13.41053],
  ['America/New_York', 'dashboard:newYork', 40.71427, -74.00597],
  ['America/Chicago', 'dashboard:chicago', 41.85003, -87.65005],
  ['America/Los_Angeles', 'dashboard:losAngeles', 34.05223, -118.24368],
  ['Asia/Dubai', 'dashboard:dubai', 25.07725, 55.30927],
  ['Asia/Kolkata', 'dashboard:calcutta', 22.56263, 88.36304],
  ['Asia/Shanghai', 'dashboard:beijing', 39.9075, 116.39723],
  ['Asia/Tokyo', 'dashboard:tokyo', 35.6895, 139.69171],
  ['Asia/Singapore', 'dashboard:singapore', 1.28967, 103.85007],
  ['Australia/Sydney', 'dashboard:sydney', -33.86785, 151.20732],
  ['Pacific/Auckland', 'dashboard:auckland', -36.84853, 174.76349],
];
export const clockRegions = regionPresets.map(([zone, key]) => [zone, key ? tText(key) : 'UTC']);

export function clockRegionCity(timezone) {
  const preset = regionPresets.find(([zone]) => zone === timezone);
  const city = {timezone, label: ''};
  if (preset?.length === 4) {
    city.latitude = preset[2];
    city.longitude = preset[3];
  }
  return city;
}

export function clockCities(config) {
  const cities = config.cities?.length ? config.cities.slice(0, 4) : [config];
  return cities.map(({timezone = 'local', label = '', city_name, latitude, longitude}) => {
    if (Number.isFinite(latitude) && Number.isFinite(longitude)) {
      return city_name ? {timezone, label, city_name, latitude, longitude} : {timezone, label, latitude, longitude};
    }
    // Old search results kept the city name and zone but discarded coordinates.
    // Only recover a matching named preset. A timezone alone is ambiguous.
    if (label) {
      const preset = regionPresets.find(([zone]) => zone === timezone);
      if (preset?.length === 4 && Object.keys(languages).some(lng =>
        tText(preset[1], {lng}).toLowerCase() === label.trim().toLowerCase())) {
        return {...clockRegionCity(timezone), label};
      }
    }
    return {timezone, label};
  });
}

export function clockTimezone(timeZone='local'){
  return timeZone==='local'?(Intl.DateTimeFormat().resolvedOptions().timeZone||'UTC'):timeZone;
}
export function clockCity(timeZone){
  const zone=clockTimezone(timeZone);
  return clockRegions.find(([value])=>value===zone)?.[1]||zone.split('/').at(-1).replaceAll('_',' ');
}
const formatters=new Map();
function formatter(timeZone,options){
  timeZone=clockTimezone(timeZone);
  const key=JSON.stringify([timeZone,options]);
  if(!formatters.has(key)){
    if(formatters.size>=80)formatters.delete(formatters.keys().next().value);
    formatters.set(key,new Intl.DateTimeFormat(locale(),{timeZone,...options}));
  }
  return formatters.get(key);
}
const parts=(date,timeZone,options)=>Object.fromEntries(formatter(timeZone,options).formatToParts(date).filter(p=>p.type!=='literal').map(p=>[p.type,p.value]));
export function clockParts(date,timeZone){
  const p=parts(date,timeZone,{year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
  return {year:Number(p.year),month:Number(p.month),day:Number(p.day),hour:Number(p.hour),minute:Number(p.minute),second:Number(p.second)};
}
const pad=value=>String(value).padStart(2,'0');
export function clockTime(p,config){
  const hour=config.hour_format==='12h'?(p.hour%12||12):p.hour;
  return `${pad(hour)}:${pad(p.minute)}${config.show_seconds?':'+pad(p.second):''}${config.hour_format==='12h'?(p.hour<12?' AM':' PM'):''}`;
}
export function clockOffset(date,timeZone){
  const offset=parts(date,timeZone,{timeZoneName:'longOffset'}).timeZoneName;
  return offset.replace(/^(GMT|UTC)/,'UTC');
}
export function clockDate(date,config){
  const p=clockParts(date,config.timezone),day=pad(p.day),month=pad(p.month);
  if(config.date_format==='yyyy-mm-dd')return `${p.year}-${month}-${day}`;
  if(config.date_format==='dd/mm/yyyy')return `${day}/${month}/${p.year}`;
  if(config.date_format==='long')return formatter(config.timezone,{day:'numeric',month:'long',year:'numeric'}).format(date);
  if(config.date_format==='weekday')return formatter(config.timezone,{weekday:'long',day:'numeric',month:'long',year:'numeric'}).format(date);
  if(config.date_format==='custom'){
    const long=parts(date,config.timezone,{day:'numeric',month:'long',weekday:'long'}),short=parts(date,config.timezone,{day:'numeric',month:'short',weekday:'short'});
    const tokens={YYYY:String(p.year),YY:String(p.year).slice(-2),MM:month,M:String(p.month),DD:day,D:String(p.day),MMMM:long.month,MMM:short.month,dddd:long.weekday,ddd:short.weekday};
    return config.date_template.replace(/YYYY|MMMM|dddd|MMM|ddd|YY|MM|DD|M|D/g,token=>tokens[token]);
  }
  return `${day}.${month}.${p.year}`;
}
export function clockAngles(p,showSeconds){
  const seconds=showSeconds?p.second:0;
  return {hour:(p.hour%12)*30+p.minute/2+seconds/120,minute:p.minute*6+seconds/10,second:p.second*6};
}

// Local wall-clock policy: day begins at 08:00, night at 20:00.
export const clockPeriod=p=>p.hour>=20||p.hour<8?'night':'day';
