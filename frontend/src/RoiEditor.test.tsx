import { fireEvent, render, screen } from '@testing-library/react';
import { expect, test, vi } from 'vitest';
import { RoiEditor, sourcePoint } from './RoiEditor';

test('pointer coordinates account for letterboxing and clamp to source', () => {
  const rect = {left:10,top:20,width:500,height:500};
  expect(sourcePoint(260,270,rect,1000,500)).toEqual({x:500,y:250});
  expect(sourcePoint(0,0,rect,1000,500)).toEqual({x:0,y:0});
  expect(sourcePoint(999,999,rect,1000,500)).toEqual({x:1000,y:500});
});

test('hides pixel inputs and confirms valid regions selected on the video', () => {
  const confirm = vi.fn();
  const value = {width:1000,height:600,duration_seconds:10,roi:null,net_roi:null,confirmed:false};
  const {unmount} = render(<RoiEditor src='/video' value={value} disabled={false} onConfirm={confirm}/>);
  expect(screen.getByRole('button',{name:'确认区域并开始识别'})).toBeDisabled();
  expect(screen.queryByRole('spinbutton')).not.toBeInTheDocument();
  expect(screen.queryByText(/原视频像素/)).not.toBeInTheDocument();
  unmount();
  render(<RoiEditor src='/video' value={{...value,roi:{x1:0,y1:0,x2:1000,y2:600},net_roi:{x1:400,y1:200,x2:500,y2:300}}} disabled={false} onConfirm={confirm}/>);
  fireEvent.click(screen.getByRole('button',{name:'确认区域并开始识别'}));
  expect(confirm).toHaveBeenCalledWith({x1:0,y1:0,x2:1000,y2:600},{x1:400,y1:200,x2:500,y2:300});
});


test('starts preview at the beginning even when an existing task suggests another frame', () => {
  render(<RoiEditor src='/video' value={{width:1000,height:600,duration_seconds:30,roi:null,net_roi:null,confirmed:false,preview_time_seconds:12}} disabled={false} onConfirm={vi.fn()}/>);
  const video = screen.getByLabelText('区域设置视频') as HTMLVideoElement;
  video.currentTime = 12;
  fireEvent.loadedMetadata(video);
  expect(video.currentTime).toBe(0);
  expect(screen.getByLabelText('预览时间')).toHaveValue('0');
  vi.spyOn(video, 'pause').mockImplementation(() => {});
  fireEvent.change(screen.getByLabelText('预览时间'), {target:{value:'5'}});
  expect(video.currentTime).toBe(5);
});
